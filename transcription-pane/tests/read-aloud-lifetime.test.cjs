// Read Aloud player URL lifetime and ownership: the bounded read-behind, the measured backward timeline and the
// protected tickets, driven through the real static/read-aloud.js in a Node VM. Everything is offline: an
// instrumented URL, an Audio stub whose duration belongs to the loaded chunk, and a fetch whose synthesis, blob,
// metadata and play promises can be released one at a time so the interleaving is tested, not only its end state.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(__dirname, '..', 'static');
const defaults = fs.readFileSync(path.join(staticDir, 'refine-defaults.js'), 'utf8');
const core = fs.readFileSync(path.join(staticDir, 'refine-core.js'), 'utf8');
const settings = fs.readFileSync(path.join(staticDir, 'refine-settings.js'), 'utf8');
const contextService = fs.readFileSync(path.join(staticDir, 'context-service.js'), 'utf8');
const readAloud = fs.readFileSync(path.join(staticDir, 'read-aloud.js'), 'utf8');

async function settle() {
  for (let i = 0; i < 24; i++) await new Promise(resolve => setImmediate(resolve));
}

function storage() {
  const values = new Map();
  return {
    getItem: name => (values.has(name) ? values.get(name) : null),
    setItem: (name, value) => { values.set(name, String(value)); },
    removeItem: name => { values.delete(name); },
    clear: () => values.clear(),
  };
}

// The real createPlayer over a saved reading: URL create/revoke is instrumented, each loaded chunk has its own
// measured audio duration, and a fetch, blob, metadata event or play() can be held and released by the test.
function lifetimeRig({ parts = 12, seconds = null, real = null, complete = true, globals = null } = {}) {
  const estimates = seconds || Array.from({ length: parts }, () => 10);
  const measured = real || estimates;

  let sequence = 0;
  const created = [], revoked = [], urlChunk = new Map(), liveUrlChunk = new Map(), urlAudio = new Map();
  const URL = {
    createObjectURL(blob) {
      const url = 'blob:read-aloud-' + (++sequence);
      urlChunk.set(url, blob.chunk);
      urlAudio.set(url, blob);
      liveUrlChunk.set(url, blob.chunk);
      created.push({ url, chunk: blob.chunk, generation: blob.generation });
      return url;
    },
    revokeObjectURL(url) {
      revoked.push(url);
      liveUrlChunk.delete(url);
    },
  };

  const fetched = [], requests = [], fetchHolds = new Set(), fetchWaiters = [];
  let generation = { createdAt: 100, sourceHash: 'a'.repeat(64) }, replacement = false;
  const blobHolds = new Set(), blobWaiters = [];
  const metadataHolds = new Map(), metadataWaiters = [];
  let playHolds = 0; const playWaiters = [], playErrors = [], plays = [];

  const fetch = (url, init = {}) => {
    const body = JSON.parse(init.body), chunk = body.chunk;
    fetched.push(chunk);
    requests.push(body);
    const answer = () => body.generation && (body.generation.createdAt !== generation.createdAt || body.generation.sourceHash !== generation.sourceHash) ? {
      ok: false, status: 409, json: async () => ({ status: 'replaced', error: 'This result was regenerated meanwhile; play it again.' }),
    } : ({
      ok: true,
      blob: async () => {
        if (blobHolds.delete(chunk)) await new Promise(resolve => blobWaiters.push({ chunk, resolve }));
        return { chunk, generation: generation.createdAt, seconds: replacement ? 5 : measured[chunk] };
      },
      headers: { get: key => (key === 'X-Read-Aloud-Seconds' ? (estimates[chunk] == null ? null : String(estimates[chunk])) : null) },
    });
    if (!fetchHolds.delete(chunk)) return Promise.resolve(answer());
    return new Promise((resolve, reject) => fetchWaiters.push({ chunk, resolve: () => resolve(answer()), reject }));
  };

  class Audio {
    constructor() {
      this._src = ''; this.readyState = 0; this.duration = NaN; this._currentTime = 0; this.paused = true;
      this.ended = false; this.error = null; this.playbackRate = 1; this.defaultPlaybackRate = 1;
      this.listeners = {}; this.onended = null; this.onpause = null; this.onplay = null;
      this.loads = 0; this.currentTimeSets = [];
    }
    get currentTime() { return this._currentTime; }
    set currentTime(value) { this.currentTimeSets.push({ value, src: this._src, readyState: this.readyState }); this._currentTime = value; }
    get src() { return this._src; }
    set src(value) {
      this._src = value; this.readyState = 0; this._currentTime = 0; this.ended = false; this.paused = true;
      const chunk = urlChunk.get(value);
      this.duration = NaN;
      const fire = () => { this.readyState = 1; this.duration = chunk !== undefined && urlAudio.get(value).seconds != null ? urlAudio.get(value).seconds : NaN;
        for (const fn of [...(this.listeners.loadedmetadata || [])]) fn(); };
      const holds = metadataHolds.get(chunk) || 0;
      if (holds > 0) { metadataHolds.set(chunk, holds - 1); metadataWaiters.push({ chunk, fire }); }
      else setImmediate(() => { if (this._src === value) fire(); });
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter(other => other !== fn); }
    play() {
      plays.push({ chunk: urlChunk.get(this.src), at: this.currentTime, ended: this.ended });
      if (playErrors.length) return Promise.reject(playErrors.shift());
      const go = () => { this.paused = false; this.ended = false; if (typeof this.onplay === 'function') this.onplay(); };
      if (playHolds > 0) { playHolds--; return new Promise(resolve => playWaiters.push({ resolve: () => { go(); resolve(); } })); }
      go();
      return Promise.resolve();
    }
    pause() { this.paused = true; }
    removeAttribute() { this._src = ''; this.readyState = 0; this.duration = NaN; }
    load() { this.loads += 1; this.ended = false; this.error = null; }
  }

  const audio = new Audio(), statuses = [], failures = [], highlights = [];
  let ended = 0;
  const doc = { hidden: false };
  const view = { audio, doc, rate: 1.35, highlight: index => highlights.push(index), paint() {},
    status: text => statuses.push(text), ready: text => statuses.push(text), fail: error => failures.push(error), ended: () => { ended += 1; } };
  const item = { id: 'item-1', text: 'A saved reading.', complete, ...generation,
    chunks: Array.from({ length: parts }, (_, index) => ({ text: 'Part ' + index + '.', chars: 450,
      seconds: estimates[index] == null ? null : estimates[index], cached: false })) };

  const context = { btoa, localStorage: storage(), fetch, URL, URLSearchParams, setTimeout, clearTimeout, ...(globals || {}) };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  const player = context.opcReadAloud.createPlayer(view, item);

  const takeWaiter = (list, chunk) => {
    const at = list.findIndex(waiter => waiter.chunk === chunk);
    return at < 0 ? null : list.splice(at, 1)[0];
  };
  const urlsFor = chunk => created.filter(entry => entry.chunk === chunk).map(entry => entry.url);
  const liveUrls = () => new Set(liveUrlChunk.keys());
  const liveCount = () => liveUrlChunk.size;
  const liveChunks = () => [...new Set(liveUrlChunk.values())].sort((a, b) => a - b);
  const revokedChunks = () => [...new Set(revoked.map(url => urlChunk.get(url)).filter(chunk => chunk !== undefined))].sort((a, b) => a - b);
  const fetchCount = chunk => fetched.filter(found => found === chunk).length;

  const holdFetch = chunk => { fetchHolds.add(chunk); };
  const releaseFetch = chunk => {
    const waiter = takeWaiter(fetchWaiters, chunk);
    assert.ok(waiter, 'a held fetch for part ' + chunk);
    waiter.resolve();
  };
  const failFetch = (chunk, error) => {
    const waiter = takeWaiter(fetchWaiters, chunk);
    assert.ok(waiter, 'a held fetch for part ' + chunk);
    waiter.reject(error);
  };
  const holdBlob = chunk => { blobHolds.add(chunk); };
  const releaseBlob = chunk => {
    const waiter = takeWaiter(blobWaiters, chunk);
    assert.ok(waiter, 'a held blob for part ' + chunk);
    waiter.resolve();
  };
  const holdNextMetadata = chunk => { metadataHolds.set(chunk, (metadataHolds.get(chunk) || 0) + 1); };
  const releaseMetadata = chunk => {
    const waiter = takeWaiter(metadataWaiters, chunk);
    assert.ok(waiter, 'a held metadata event for part ' + chunk);
    waiter.fire();
  };
  const holdNextPlay = () => { playHolds += 1; };
  const releasePlay = () => { assert.ok(playWaiters.length, 'a held play()'); playWaiters.shift().resolve(); };

  const finish = () => {
    assert.ok(Number.isFinite(audio.duration) && audio.duration > 0, 'the current part has its measured duration');
    audio.currentTime = audio.duration;
    audio.ended = true;
    if (typeof audio.onended === 'function') audio.onended();
  };

  const playTo = async index => {
    await settle();
    for (let guard = 0; player.index !== index; guard++) {
      assert.ok(guard < 200, 'the player advances to part ' + index);
      assert.equal(player.playing, true, 'part ' + player.index + ' is playing');
      finish();
      await settle();
    }
    assert.equal(player.index, index);
    assert.equal(player.playing, true);
    assert.equal(audio.paused, false);
  };

  const replace = (sourceHash = generation.sourceHash) => { generation = { createdAt: generation.createdAt + 1, sourceHash }; replacement = true; };
  return { player, audio, doc, item, context, statuses, failures, highlights, fetched, requests, created, revoked, replace, plays,
    rejectNextPlay: error => playErrors.push(error),
    fetchCount, liveUrls, liveCount, liveChunks, revokedChunks, urlsFor, urlChunk, endedCount: () => ended,
    holdFetch, releaseFetch, failFetch, holdBlob, releaseBlob, holdNextMetadata, releaseMetadata, holdNextPlay, releasePlay,
    finish, playTo, settle };
}

test('continuity: a queued pause from the previous source cannot suppress the next part end', async () => {
  const r = lifetimeRig({ parts: 6 });
  try {
    r.player.start(); await settle();
    r.finish(); await settle();
    assert.equal(r.player.index, 1);
    assert.equal(r.audio.paused, false);
    r.audio.onpause(); // source replacement queued a pause; the same element is already playing the new source
    assert.equal(r.player.playing, true, 'a stale event must be checked against current media state');
    for (let index = 2; index < 6; index++) {
      r.finish(); await settle();
      assert.equal(r.player.index, index, 'the next genuine end advances exactly once');
      assert.equal(r.audio.paused, false);
    }
    r.finish(); await settle();
    assert.equal(r.endedCount(), 1);
  } finally { r.player.destroy(); }
});

test('continuity: normal zero-offset part advance starts the unlocked element without waiting for metadata', async () => {
  const r = lifetimeRig({ parts: 6 });
  try {
    r.player.start(); await settle();
    r.holdNextMetadata(1);
    r.finish(); await settle();
    assert.equal(r.player.index, 1);
    assert.equal(r.audio.paused, false, 'a background-delayed metadata event must not gate the next play request');
    r.releaseMetadata(1); await settle();
    await r.playTo(5);
    r.finish(); await settle();
    assert.equal(r.endedCount(), 1);
  } finally { r.player.destroy(); }
});

test('continuity: foreground recovery keeps the interrupted part source and exact position, then crosses several more blocks', async () => {
  const r = lifetimeRig({ parts: 7 });
  try {
    r.player.start(); await r.playTo(2);
    const source = r.audio.src, fetched = r.fetched.length;
    r.audio.currentTime = 4.25; r.doc.hidden = true;
    r.audio.paused = true; r.audio.onpause();
    assert.equal(r.player.playing, false);
    r.doc.hidden = false; r.player.recover(); r.player.recover(); await settle();
    assert.equal(r.audio.src, source); assert.equal(r.audio.currentTime, 4.25);
    assert.equal(r.fetched.length, fetched);
    assert.equal(r.plays.filter(p => p.chunk === 2).length, 2, 'one initial play and one recovery, not a replay loop');
    await r.playTo(6); r.finish(); await settle();
    assert.equal(r.endedCount(), 1);
  } finally { r.player.destroy(); }
});

test('continuity: a deliberate pause and a paused seek stay paused on foreground recovery', async () => {
  const r = lifetimeRig({ parts: 7 });
  try {
    r.player.start(); await r.playTo(3);
    r.player.pause();
    const plays = r.plays.length;
    r.player.recover(); await settle();
    assert.equal(r.plays.length, plays);
    r.player.seek(12); await settle(); r.player.recover(); await settle();
    assert.equal(r.audio.paused, true); assert.equal(r.player.playing, false);
    assert.equal(r.plays.length, plays);
    r.finish(); await settle();
    assert.equal(r.endedCount(), 0, 'a paused end never earns completion');
    r.player.destroy(); r.player.recover(); await settle();
    assert.equal(r.plays.length, plays);
  } finally { r.player.destroy(); }
});

test('continuity: an interrupted next-part play is retried only by a recovery event and never replays an earlier block', async () => {
  const r = lifetimeRig({ parts: 6 });
  try {
    r.player.start(); await settle();
    r.rejectNextPlay(Object.assign(new Error('interrupted by iOS'), { name: 'NotAllowedError' }));
    r.finish(); await settle();
    assert.equal(r.player.index, 1); assert.equal(r.audio.paused, true);
    assert.match(r.statuses.at(-1), /Playback interrupted/);
    const count = r.plays.length;
    await settle(); assert.equal(r.plays.length, count, 'there is no timer-driven retry');
    r.player.recover(); await settle();
    assert.equal(r.plays.at(-1).chunk, 1);
    assert.equal(r.plays.filter(p => p.chunk === 0).length, 1);
    await r.playTo(5); r.finish(); await settle();
    assert.equal(r.endedCount(), 1);
  } finally { r.player.destroy(); }
});

test('continuity: a second interrupted play remains bounded and a later explicit pause cancels recovery', async () => {
  const r = lifetimeRig({ parts: 6 });
  try {
    r.player.start(); await settle();
    r.rejectNextPlay(Object.assign(new Error('interrupted'), { name: 'AbortError' }));
    r.finish(); await settle();
    r.rejectNextPlay(Object.assign(new Error('a tap is required'), { name: 'NotAllowedError' }));
    r.player.recover(); await settle();
    const count = r.plays.length;
    await settle(); assert.equal(r.plays.length, count);
    r.player.pause(); r.player.recover(); await settle();
    assert.equal(r.plays.length, count); assert.equal(r.endedCount(), 0);
    r.player.resume(); await settle();
    assert.equal(r.audio.paused, false);
  } finally { r.player.destroy(); }
});

test('continuity: a capture-generation-pinned part fetch interrupted in the background retries its target, not old speech', async () => {
  const r = lifetimeRig({ parts: 6 });
  try {
    r.holdFetch(1); r.player.start(); await settle();
    r.finish(); await settle();
    r.doc.hidden = true;
    r.failFetch(1, new TypeError('network lost on app switch')); await settle();
    assert.equal(r.player.index, 1); assert.equal(r.audio.paused, true);
    r.doc.hidden = false; r.player.recover(); await settle();
    assert.equal(r.fetchCount(1), 2);
    assert.ok(r.requests.every(request => request.generation.createdAt === 100));
    assert.equal(r.player.index, 1); assert.equal(r.audio.paused, false);
    assert.equal(r.plays.filter(p => p.chunk === 0).length, 1);
    await r.playTo(5); r.finish(); await settle();
    assert.equal(r.endedCount(), 1);
  } finally { r.player.destroy(); }
});

test('U58 S5: more than eight played parts bound live URLs and keep each part synthesized once', async () => {
  // Pre-fix: P.loaded never shrinks, so all 20 created URLs stay live and nothing is revoked.
  const r = lifetimeRig({ parts: 20 });
  r.player.start();
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [0, true, false]);

  let peak = r.liveCount();
  for (let index = 1; index < 20; index++) {
    r.finish();
    await r.settle();
    assert.deepEqual([r.player.index, r.player.playing], [index, true]);
    assert.ok(r.liveCount() <= 10, 'live URLs at part ' + index + ': ' + r.liveCount());
    peak = Math.max(peak, r.liveCount());
  }

  assert.ok(peak <= 10, 'peak live URLs ' + peak);
  assert.ok(r.liveCount() <= 9, 'the last part has no read-ahead: ' + r.liveCount());
  assert.ok(r.revokedChunks().includes(0), 'the oldest part was evicted');
  assert.ok(r.revokedChunks().includes(10), 'part 11 was evicted');
  for (let index = 0; index < 20; index++) assert.equal(r.fetchCount(index), 1, 'part ' + index + ' awaited the read-ahead instead of a refetch');
  assert.equal(new Set(r.revoked).size, r.revoked.length, 'no URL is revoked twice');
  for (const entry of r.created) assert.ok(r.liveUrls().has(entry.url) || r.revoked.includes(entry.url), 'URL accounted for: ' + entry.url);
  assert.deepEqual(r.failures, []);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
  assert.equal(r.audio.src, '');
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1, 'disposed once: ' + entry.url);
});

const ESTIMATES = Array.from({ length: 14 }, () => 20);
const MEASURED = Array.from({ length: 14 }, (_, index) => (index % 2 === 0 ? 60 : 5));

test('U58 S5: a backward measured seek refetches an evicted part and keeps the timeline while playing', async () => {
  // Pre-fix: retain-all leaves part 0 loaded and its URL unrevoked (one fetch, no revocation). A duration-loss
  // mutant keeps the 20 s estimate for part 0 and lands on part 3 at 10 s instead of part 1 at 50 s.
  const r = lifetimeRig({ parts: 14, seconds: ESTIMATES, real: MEASURED });
  r.player.start();
  await r.playTo(11);
  assert.ok(r.revokedChunks().includes(0), 'the first part was evicted');
  assert.equal(r.item.chunks[0].seconds, 60, 'the measured duration is kept in item.chunks');
  assert.equal(r.item.chunks[1].seconds, 5);
  assert.equal(r.item.chunks[12].seconds, 20, 'an unplayed part keeps its estimate');
  assert.equal(r.player.startOf(1), 60);
  assert.equal(r.player.startOf(2), 65);
  assert.equal(r.player.startOf(12), 390);
  const firstUrl = r.urlsFor(0)[0];

  r.holdNextMetadata(0);
  r.player.seek(50);
  await r.settle();
  assert.equal(r.fetchCount(0), 2, 'the evicted part is refetched');
  assert.equal(r.player.index, 0);
  assert.equal(r.player.playing, true, 'the playing intent survives the refetch');
  assert.equal(r.audio.paused, true, 'the refetched part is still preparing');
  assert.equal(r.urlChunk.get(r.audio.src), 0);
  assert.ok(r.liveUrls().has(r.audio.src));
  assert.equal(r.player.startOf(1), 60, 'the refetch keeps the measured start');
  assert.equal(r.player.startOf(2), 65);
  assert.equal(r.player.position(), 50);

  r.releaseMetadata(0);
  await r.settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing, r.audio.paused], [0, 50, true, false]);
  assert.equal(r.player.position(), 50);
  assert.equal(r.statuses.at(-1), 'Playing part 1 of 14');
  assert.equal(r.player.startOf(1), 60);
  assert.equal(r.item.chunks[0].seconds, 60);
  assert.ok(r.revoked.includes(firstUrl), 'the old URL was revoked, not leaked');
  assert.deepEqual(r.failures, []);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1);
});

test('U58 S5: a backward skip while paused refetches the evicted part and stays paused', async () => {
  // Pre-fix: no refetch and no revocation. A duration-loss mutant uses 20 s for every part and clamps the target to 0 s.
  const r = lifetimeRig({ parts: 14, seconds: ESTIMATES, real: MEASURED });
  r.player.start();
  await r.playTo(11);
  r.player.toggle();
  assert.deepEqual([r.player.playing, r.audio.paused], [false, true]);

  r.player.skip(-360);
  await r.settle();
  assert.equal(r.fetchCount(0), 2, 'the evicted part is refetched');
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing, r.audio.paused], [0, 25, false, true]);
  assert.equal(r.player.position(), 25);
  assert.equal(r.statuses.at(-1), 'Paused · part 1 of 14');
  assert.equal(r.player.startOf(1), 60);
  assert.equal(r.item.chunks[0].seconds, 60);
  assert.deepEqual(r.failures, []);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
});

for (const paused of [false, true]) test('U58 W2: evicted measured back-seek after same-source replacement never publishes replacement audio' + (paused ? ' while paused' : ''), async () => {
  const r = lifetimeRig({ parts: 14, seconds: ESTIMATES, real: MEASURED });
  r.player.start(); await r.playTo(13);
  const oldText = r.item.text, oldParts = r.item.chunks.map(chunk => chunk.text);
  assert.ok(r.revokedChunks().includes(0)); assert.equal(r.item.chunks[0].seconds, 60);
  assert.equal(r.player.startOf(12), 390);
  if (paused) r.player.toggle();
  r.replace(); // stable id and sourceHash, only createdAt changes, before the refetch begins
  const count = r.created.length;
  r.player.seek(50); await settle();
  assert.equal(r.fetchCount(0), 2, 'the old measured part really requires a refetch');
  assert.equal(r.created.length, count, 'no mixed-generation URL is published');
  assert.ok(r.created.every(entry => entry.generation === 100));
  assert.equal(r.failures.length, 1); assert.equal(r.failures[0].reason, 'replaced');
  assert.equal(r.audio.paused, true); assert.equal(r.player.playing, false);
  assert.equal(r.item.text, oldText); assert.deepEqual(r.item.chunks.map(chunk => chunk.text), oldParts);
  assert.equal(r.item.chunks[0].seconds, 60); assert.equal(r.player.startOf(12), 390);
  assert.equal(r.endedCount(), 0);
  assert.deepEqual(r.requests.at(-1).generation, { createdAt: 100, sourceHash: 'a'.repeat(64) });
  // Retained matching-generation audio is still usable; replacement does not prohibit two-device work or silence it.
  r.player.jump(13); await settle();
  assert.equal(r.player.playing, true); assert.equal(r.audio.paused, false);
  assert.equal(r.created.length, count); assert.equal(r.fetchCount(13), 1);
  r.finish(); await settle();
  assert.equal(r.endedCount(), 0, 'unavailable old audio cannot turn the retained tail into a completed reading');
  r.player.destroy(); assert.equal(r.liveCount(), 0);
});

test('U58 W2: a never-loaded part is pinned too, while same-generation retained audio remains playable', async () => {
  const r = lifetimeRig({ parts: 14, seconds: ESTIMATES, real: MEASURED });
  r.player.start(); await settle(); r.replace();
  r.player.jump(12); await settle();
  assert.ok(r.created.every(entry => entry.generation === 100), 'a never-loaded part cannot adopt replacement speech');
  assert.equal(r.failures[0].reason, 'replaced'); assert.equal(r.endedCount(), 0);
  r.player.jump(0); await settle(); assert.equal(r.audio.paused, false);
  r.player.destroy(); assert.equal(r.liveCount(), 0);
});

test('U58 W2 control: fully available captured audio still completes normally after other-device replacement', async () => {
  const r = lifetimeRig({ parts: 2 });
  r.player.start(); await settle();
  assert.equal(r.created.length, 2, 'both matching parts are already available');
  r.replace(); r.finish(); await settle(); r.finish(); await settle();
  assert.equal(r.endedCount(), 1, 'no general two-device refusal or completion gate');
  assert.deepEqual(r.failures, []); assert.ok(r.created.every(entry => entry.generation === 100));
  assert.equal(r.requests.length, 2, 'no precheck, replacement fetch or extra synthesis');
  r.player.destroy(); assert.equal(r.liveCount(), 0);
});

test('U58 S6: held prefetch, far tap and newer tap keep the newest target through stale success and error', async () => {
  const r = lifetimeRig({ parts: 20 });
  r.holdFetch(1);
  r.player.start();
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [0, true, false]);
  assert.equal(r.fetchCount(1), 1, 'the read-ahead is already being prepared');

  r.holdFetch(5);
  r.player.jump(5);
  r.holdFetch(10);
  r.player.jump(10);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [10, true, true]);
  assert.equal(r.urlChunk.get(r.audio.src), 0);

  r.releaseFetch(1);
  await r.settle();
  assert.deepEqual([r.player.index, r.urlChunk.get(r.audio.src)], [10, 0]);
  assert.equal(r.statuses.at(-1), 'Synthesizing part 11 of 20 with ElevenLabs…');
  assert.deepEqual(r.failures, []);

  r.failFetch(5, new Error('the superseded tap failed'));
  await r.settle();
  assert.deepEqual([r.player.index, r.urlChunk.get(r.audio.src)], [10, 0]);
  assert.equal(r.statuses.at(-1), 'Synthesizing part 11 of 20 with ElevenLabs…');
  assert.deepEqual(r.failures, []);

  r.holdBlob(10);
  r.releaseFetch(10);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [10, true, true]);
  assert.equal(r.urlChunk.get(r.audio.src), 0);
  assert.equal(r.created.filter(entry => entry.chunk === 10).length, 0, 'no URL before the blob arrives');

  r.releaseBlob(10);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [10, true, false]);
  assert.equal(r.urlChunk.get(r.audio.src), 10);
  assert.equal(r.statuses.at(-1), 'Playing part 11 of 20');
  assert.deepEqual(r.fetched.slice(0, 4), [0, 1, 5, 10], 'a far tap skips the intervening synthesis');
  assert.equal(r.fetchCount(11), 1, 'the new read-ahead is prefetched once');
  assert.ok(r.liveCount() <= 10);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1);
});

test('U58 S6: the audible part and the switch target survive late loads, and the read-ahead is not refetched', async () => {
  // Pre-fix: parts 0..13 all stay live (14 URLs) before the first tap. The protected-ticket assertions fail a trim
  // that keeps only the newest target.
  const r = lifetimeRig({ parts: 40 });
  r.player.start();
  await r.playTo(12);
  assert.ok(r.liveChunks().includes(12), 'the audible part is live');
  assert.ok(r.liveChunks().includes(13), 'the one-part read-ahead is live');
  assert.ok(r.liveCount() <= 10, 'settled retention: ' + r.liveCount());
  assert.equal(r.fetchCount(13), 1, 'the read-ahead is not evicted and refetched');

  for (const chunk of [20, 21, 22, 23, 24, 25, 26, 27, 30]) r.holdFetch(chunk);
  for (const chunk of [20, 21, 22, 23, 24, 25, 26, 27, 30]) r.player.jump(chunk);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [30, true, true]);
  assert.equal(r.urlChunk.get(r.audio.src), 12, 'the old audible part is still the element source');

  for (const chunk of [20, 21, 22, 23, 24, 25, 26, 27]) r.releaseFetch(chunk);
  await r.settle();
  assert.ok(r.liveChunks().includes(12), 'a late load did not evict the audible part');
  assert.equal(r.urlChunk.get(r.audio.src), 12);

  r.holdNextPlay();
  r.releaseFetch(30);
  await r.settle();
  assert.equal(r.urlChunk.get(r.audio.src), 30);
  assert.ok(r.urlsFor(30).some(url => r.liveUrls().has(url)), 'the switch target URL is live');
  assert.deepEqual([r.player.index, r.audio.paused], [30, true]);
  assert.equal(r.statuses.at(-1), 'Synthesizing part 31 of 40 with ElevenLabs…');

  r.releasePlay();
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [30, true, false]);
  assert.equal(r.statuses.at(-1), 'Playing part 31 of 40');
  assert.equal(r.fetchCount(31), 1, 'the new read-ahead is fetched once');
  assert.ok(r.liveCount() <= 10, 'settled retention: ' + r.liveCount());
  assert.ok(r.liveUrls().has(r.audio.src));
  assert.deepEqual(r.failures, []);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1);
});

test('U58 S6: rapid obsolete loads cannot grow retention or revive audio', async () => {
  const r = lifetimeRig({ parts: 44 });
  const obsolete = [5, 8, 11, 14, 17, 20, 23, 26, 29, 32, 35, 38];
  r.player.start();
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing], [0, true]);

  for (const chunk of [...obsolete, 40]) r.holdFetch(chunk);
  for (const chunk of [...obsolete, 40]) r.player.jump(chunk);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [40, true, true]);
  assert.equal(r.urlChunk.get(r.audio.src), 0);

  r.releaseFetch(40);
  await r.settle();
  assert.deepEqual([r.player.index, r.player.playing, r.audio.paused], [40, true, false]);
  const targetUrl = r.audio.src;
  assert.equal(r.urlChunk.get(targetUrl), 40);

  for (const chunk of obsolete) {
    if (chunk === 17) r.failFetch(chunk, new Error('a superseded synthesis failed'));
    else r.releaseFetch(chunk);
    await r.settle();
    assert.equal(r.audio.src, targetUrl, 'part ' + chunk + ' did not revive old audio');
    assert.deepEqual([r.player.index, r.player.playing], [40, true]);
    assert.ok(r.liveCount() <= 10, 'live URLs after late part ' + chunk + ': ' + r.liveCount());
  }

  assert.deepEqual(r.failures, []);
  assert.equal(r.statuses.at(-1), 'Playing part 41 of 44');
  assert.ok(r.liveChunks().includes(40));
  assert.ok(r.liveChunks().includes(41));
  assert.ok(!r.liveChunks().includes(5), 'the oldest late load is not retained');
  assert.ok(r.urlsFor(5).every(url => r.revoked.includes(url)), 'an obsolete URL is either never allocated or disposed');
  assert.equal(new Set(r.revoked).size, r.revoked.length, 'no URL is revoked twice');
  for (const entry of r.created) assert.ok(r.liveUrls().has(entry.url) || r.revoked.includes(entry.url), 'URL accounted for: ' + entry.url);

  r.player.destroy();
  await r.settle();
  assert.equal(r.liveCount(), 0);
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1);
});

test('U58 S6: destroy during a pending switch revokes every owned URL exactly once and lands no late audio', async () => {
  const r = lifetimeRig({ parts: 12 });
  r.player.start();
  await r.settle();
  assert.deepEqual([r.player.index, r.audio.paused], [0, false]);

  r.holdFetch(5);
  r.player.jump(5);
  await r.settle();
  r.holdNextMetadata(5);
  r.releaseFetch(5);
  await r.settle();
  assert.equal(r.urlChunk.get(r.audio.src), 5);
  assert.equal(r.player.playing, true);

  r.holdFetch(9);
  r.player.jump(9);
  await r.settle();
  r.player.destroy();
  await r.settle();
  assert.equal(r.audio.src, '');
  assert.equal(r.liveCount(), 0);
  assert.deepEqual(r.failures, []);
  const statusesBefore = r.statuses.length;

  r.releaseFetch(9);
  await r.settle();
  r.releaseMetadata(5);
  await r.settle();
  assert.equal(r.liveCount(), 0);
  assert.equal(r.audio.src, '');
  assert.deepEqual(r.failures, []);
  assert.equal(r.statuses.length, statusesBefore, 'nothing speaks after close');
  for (const entry of r.created) assert.equal(r.revoked.filter(url => url === entry.url).length, 1, 'disposed once: ' + entry.url);
});

test('U58 S7: a forward pending seek and additive skips keep pause intent and never report a genuine end', async () => {
  const r = lifetimeRig({ parts: 4, seconds: [30, 30, 30, 30] });
  r.holdFetch(1);
  r.player.start(); await settle();
  r.player.seek(35); r.player.skip(10); r.player.skip(10);
  assert.equal(r.player.position(), 55);
  r.player.toggle();
  assert.equal(r.player.playing, false);
  r.finish(); // the old audio ending cannot hijack the pending target or notify the outer policy
  r.releaseFetch(1); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing, r.audio.paused], [1, 25, false, true]);
  assert.equal(r.endedCount(), 0);
  r.player.seek(999); await settle();
  assert.equal(r.player.playing, false);
  assert.equal(r.endedCount(), 0);
  r.player.destroy();
});

test('U58 S7: incomplete growing holds resume on full-item growth; only genuinely played completion notifies next', async () => {
  for (const outcome of ['grow', 'complete', 'failed', 'skipped', 'paused']) {
    const r = lifetimeRig({ parts: 1, seconds: [10, 10], complete: false });
    r.player.start(); await settle();
    if (outcome === 'skipped') { r.player.seek(999); await settle(); } else r.finish();
    assert.equal(r.endedCount(), 0);
    if (outcome === 'paused') r.player.toggle();
    if (outcome === 'grow') {
      r.player.grow({ ...r.item, text: 'The full saved words.', complete: true,
        chunks: [...r.item.chunks, { index: 1, text: 'Next part.', chars: 150, seconds: 10 }] });
      await settle();
      assert.deepEqual([r.player.index, r.player.playing], [1, true]);
      assert.equal(r.endedCount(), 0);
      r.finish();
    } else r.player.finish(outcome !== 'failed');
    assert.equal(r.endedCount(), outcome === 'grow' || outcome === 'complete' ? 1 : 0, outcome);
    r.player.destroy();
    assert.equal(r.liveCount(), 0);
  }
});

test('Piece (a): ticket-scoped waitingPlay never wedges Play when superseded during preparePlayback', async () => {
  const gates = [];
  const r = lifetimeRig({
    parts: 3,
    globals: {
      opcDictation: {
        preparePlayback: () => new Promise(resolve => gates.push(resolve)),
      },
    },
  });
  r.player.start();
  await settle();
  assert.equal(gates.length, 1, 'part 0 waiting in preparePlayback before beforePlay');

  // Supersede with a paused seek(15) (part 1, play=false -> does NOT enter startAudio/beforePlay),
  // then let stale part 0's preparePlayback resolve. On base code, boolean P.waitingPlay stays latched true forever!
  r.player.pause();
  r.player.seek(15);
  await settle();
  gates[0]();
  await settle();
  assert.deepEqual([r.player.index, r.player.playing], [1, false]);

  // Pressing Play (toggle() -> resume()) must NOT be wedged by stale P.waitingPlay
  r.player.toggle();
  await settle();
  assert.equal(gates.length, 2, 'Play entered startAudio instead of staying wedged on stale waitingPlay');
  gates[1]();
  await settle();
  assert.equal(r.player.playing, true);
  r.player.destroy();
});

test('Piece (a): audio.ended && !P.ended updates onpause and resume() advances instead of wedging Play', async () => {
  const r = lifetimeRig({ parts: 3, seconds: [5, 5, 5] });
  r.player.start();
  await settle();
  assert.deepEqual([r.player.index, r.player.playing], [0, true]);

  // Simulate iOS/browser ended state where onended was missed so P.ended stayed false, and onpause fired
  r.audio.currentTime = 5;
  r.audio.paused = true;
  r.audio.ended = true;
  r.audio.onpause();
  assert.equal(r.player.playing, false, 'onpause clears P.playing even when audio.ended is true');

  const playsBefore = r.plays.length;
  r.player.resume();
  await settle();
  assert.equal(r.player.index, 1, 'resume() advances to part 1 instead of calling play() on ended part 0');
  assert.equal(r.player.playing, true);
  assert.ok(r.plays.length > playsBefore);
  assert.equal(r.plays.at(-1).chunk, 1);

  // On the final part, audio.ended && !P.ended restarts from part 0 via forceReload
  r.player.jump(2);
  await settle();
  r.audio.currentTime = 5;
  r.audio.paused = true;
  r.audio.ended = true;
  r.audio.onpause();
  const loadsBefore = r.audio.loads;
  r.player.resume();
  await settle();
  assert.equal(r.player.index, 0, 'resume() on ended final part replays from part 0');
  assert.equal(r.player.playing, true);
  assert.ok(r.audio.loads > loadsBefore, 'forceReload called synchronous audio.load()');
  r.player.destroy();
});

test('Piece (a): load(i) returning null surfaces a plain load error instead of TypeError into interrupted=load', async () => {
  const r4 = lifetimeRig({ parts: 14 });
  r4.holdBlob(1);
  r4.player.start();
  await settle(); // part 0 plays -> prefetches part 1 (held in blob)
  r4.player.jump(12); // P.audible becomes 12, so retained(1) is false while pending.get(1) is still held
  await settle();
  // Release blob(1), let the inner async IIFE check !retained(1) and fulfill with null,
  // while pending.get(1) is still in P.pending before finally deletes it, then jump(1) awaits that null result!
  r4.releaseBlob(1);
  for (let t = 0; t < 3; t++) await Promise.resolve();
  r4.player.jump(1);
  await settle();
  assert.equal(r4.failures.length, 1, 'null load surfaced an explicit error');
  assert.notEqual(r4.failures[0].name, 'TypeError', 'never throws TypeError dereferencing null.seconds');
  assert.equal(r4.player.playing, false);
  // Because it is not misclassified as interrupted=load, recover() does NOT loop-retry it
  const fetchesAfter = r4.fetchCount(1);
  r4.player.recover();
  await settle();
  assert.equal(r4.fetchCount(1), fetchesAfter, 'null load error does not set P.interrupted=load');
  r4.player.destroy();
});

test('Piece (a) L2: forward skip from short part 0 into unmeasured longer part 1 never uses part 0 duration', async () => {
  // Part 0 is short (3s); part 1 is unmeasured (seconds: null) with real duration 25s; part 2 is 10s
  const r = lifetimeRig({ parts: 3, seconds: [3, null, 10], real: [3, 25, 10] });
  r.player.start();
  await settle();
  assert.deepEqual([r.player.index, r.audio.duration], [0, 3]);

  // Skip +10s from t=1 on part 0 -> offset 8s into part 1 (which is > part 0's 3s, < part 1's 25s)
  r.audio.currentTime = 1;
  r.player.skip(10);
  await settle();
  assert.equal(r.player.index, 1, 'part 0 duration (3s) must NOT skip unmeasured part 1 (25s)');
  assert.equal(r.audio.currentTime, 8, 'lands at 8s inside part 1');
  assert.equal(r.player.playing, true);
  r.player.destroy();
});

test('Piece (a) L2: +10s on unmeasured final chunk clamps to end and +10s while already ended is a no-op', async () => {
  const r = lifetimeRig({ parts: 1, seconds: [null], real: [5] });
  r.holdNextMetadata(0);
  r.player.start();
  await settle();
  assert.equal(r.player.index, 0);
  assert.equal(r.player.playing, true, 'zero-offset play starts without awaiting metadata ([ap:4CSY6G])');

  // Tap +10s while final chunk is still unmeasured (seconds: null, readyState: 0)
  r.audio.currentTime = 2;
  r.player.skip(10);
  await settle();
  r.releaseMetadata(0);
  await settle();
  assert.equal(r.player.playing, false, '+10s past unmeasured final chunk finishes cleanly');
  assert.equal(r.endedCount(), 0, 'skip past end is not a genuine played end');
  assert.match(r.statuses.at(-1), /^Finished/);

  // +10s when already P.ended is a no-op at end
  const playsBefore = r.plays.length;
  const statusesBefore = r.statuses.length;
  r.player.skip(10);
  await settle();
  assert.equal(r.plays.length, playsBefore, '+10s when already ended does not call play');
  assert.equal(r.statuses.length, statusesBefore, '+10s when already ended is a no-op');
  r.player.destroy();
});

test('Piece (a) L2/L7: interrupted partial play (14.2 s) resumes at 14.2 s on resume() and recover()', async () => {
  const r = lifetimeRig({ parts: 2, seconds: [30, 30] });
  r.player.start();
  await settle();
  assert.equal(r.player.playing, true);

  // Play reaches 14.2s, then element errors (or load/play interrupts)
  r.audio.currentTime = 14.2;
  r.audio.paused = true;
  r.audio.error = { code: 2 };
  const loadsBefore = r.audio.loads;
  r.player.recover();
  await settle();
  assert.ok(r.audio.loads > loadsBefore, 'recover() forceReloads errored element');
  assert.equal(r.audio.currentTime, 14.2, 'recover() resumes at 14.2 s, not rewound to 0');
  assert.equal(r.player.playing, true);

  // Now simulate NotAllowedError / play interruption at 14.2s followed by user Play (resume())
  r.audio.currentTime = 14.2;
  r.audio.paused = true;
  r.audio.error = { code: 3 };
  const loadsBefore2 = r.audio.loads;
  r.player.resume();
  await settle();
  assert.ok(r.audio.loads > loadsBefore2, 'resume() forceReloads broken element');
  assert.equal(r.audio.currentTime, 14.2, 'resume() resumes at 14.2 s, not rewound to 0');
  assert.equal(r.player.playing, true);
  r.player.destroy();
});

test('Piece (a): zero-offset src swap skips currentTime assignment and calls audio.load() on ended element', async () => {
  const r = lifetimeRig({ parts: 2, seconds: [5, 5] });
  r.player.start();
  await settle();
  const setsOnPart0 = r.audio.currentTimeSets.filter(s => s.src === r.audio.src && s.readyState === 0);
  assert.equal(setsOnPart0.length, 0, 'skips writing currentTime on new src at offset 0');

  const loadsBefore = r.audio.loads;
  r.finish(); // part 0 ends (audio.ended = true) -> transitions to part 1 (srcChanged && wasEnded)
  await settle();
  assert.equal(r.player.index, 1);
  assert.ok(r.audio.loads > loadsBefore, 'calls synchronous audio.load() when swapping src from an ended element');
  const setsOnPart1 = r.audio.currentTimeSets.filter(s => s.src === r.audio.src && s.readyState === 0);
  assert.equal(setsOnPart1.length, 0, 'skips writing currentTime on part 1 new src at offset 0');
  r.player.destroy();
});
