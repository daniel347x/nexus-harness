#!/usr/bin/env node
// Real headless Chrome player test for Piece (a) of the Read Aloud specification.
// Adapted from Leg 2's strict-autoplay probe (probe_cdp_audio_strict.cjs):
// launches Chrome via scripts/headless_chrome.sh --full-chrome with
// --autoplay-policy=user-gesture-required, local WAV blobs, zero live ElevenLabs.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { spawn } = require('node:child_process');

const REPO = path.resolve(__dirname, '../..');
const STATIC = path.join(REPO, 'transcription-pane/static');
const DEFAULT_RECEIPT = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/read-aloud-a/chrome-player-receipt.json';

function parseArgs(argv) {
  let receipt = DEFAULT_RECEIPT;
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === '--receipt' && argv[i + 1]) receipt = argv[++i];
  }
  return { receipt };
}

function makeWav(seconds, freq = 440) {
  const rate = 8000;
  const samples = Math.floor(rate * seconds);
  const buf = Buffer.alloc(44 + samples);
  buf.write('RIFF', 0);
  buf.writeUInt32LE(36 + samples, 4);
  buf.write('WAVEfmt ', 8);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(rate, 28);
  buf.writeUInt16LE(1, 32);
  buf.writeUInt16LE(8, 34);
  buf.write('data', 36);
  buf.writeUInt32LE(samples, 40);
  for (let i = 0; i < samples; i++) {
    buf[44 + i] = Math.round(128 + 40 * Math.sin(2 * Math.PI * freq * i / rate));
  }
  return buf;
}

const WAV_LEAD = makeWav(0.8, 330);
const WAV_PARTS = [makeWav(0.65, 440), makeWav(0.65, 520), makeWav(0.65, 620)];

const HTML = `<!doctype html>
<html><head><meta charset="utf-8"><title>Read Aloud Piece (a) Chrome Player Test</title>
<link rel="stylesheet" href="/read-aloud.css">
</head><body>
<div id="m-mic"></div>
<button id="open-saved" style="position:fixed;top:10px;left:10px;z-index:99999;padding:12px 20px;">Open Saved</button>
<button id="open-ctx400" style="position:fixed;top:10px;left:180px;z-index:99999;padding:12px 20px;">Open Ctx 400</button>
<script src="/refine-defaults.js"></script>
<script src="/refine-core.js"></script>
<script src="/refine-settings.js"></script>
<script src="/read-aloud-doc.js"></script>
<script src="/read-aloud.js"></script>
<script>
window.__log = [];
const t0 = performance.now();
window.__note = (msg, extra) => window.__log.push({ t: Math.round(performance.now() - t0), msg, ...(extra || {}) });

const RealAudio = window.Audio;
window.Audio = function(...args) {
  const a = new RealAudio(...args);
  window.__lastAudio = a;
  for (const ev of ['play', 'playing', 'pause', 'ended', 'loadedmetadata', 'error']) {
    a.addEventListener(ev, () => window.__note('ev:' + ev, {
      src: a.src ? a.src.slice(0, 36) : '',
      ct: Number((a.currentTime || 0).toFixed(3)),
      paused: a.paused, ended: a.ended, rs: a.readyState
    }));
  }
  return a;
};

document.getElementById('open-saved').addEventListener('click', () => {
  localStorage.setItem('pane_read_aloud_lead_ins_v1', 'on');
  localStorage.setItem('pane_read_aloud_rate_v1', '1');
  window.__view = opcReadAloud.open({
    backend: 'claude', conversation: 'conv-chrome-a', message: 'msg-saved', part: 'text',
    text: 'Part zero.\\n\\nPart one.\\n\\nPart two.',
    time: Math.floor(Date.now() / 1000) - 60,
    speaker: 'the assistant', title: 'Chrome Piece A',
  });
});

document.getElementById('open-ctx400').addEventListener('click', () => {
  localStorage.setItem('pane_read_aloud_lead_ins_v1', 'on');
  localStorage.setItem('pane_read_aloud_rate_v1', '1');
  localStorage.setItem('refine_provider', 'openrouter');
  localStorage.setItem('refine_openrouter_api_key', 'inert-test-key');
  window.__view = opcReadAloud.open({
    backend: 'claude', conversation: 'conv-chrome-400', message: 'msg-400', part: 'text',
    text: 'Uncached text whose context fails.',
    time: Math.floor(Date.now() / 1000) - 60,
    contextQuery: { session: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67' },
    speaker: 'the assistant', title: 'Chrome Ctx 400',
  });
});

window.__snap = () => ({
  idx: window.__view?.player?.index ?? null,
  playing: window.__view?.player?.playing ?? null,
  st: document.querySelector('.ra-state')?.textContent ?? null,
  tm: document.querySelector('.ra-time')?.textContent ?? null,
  pb: document.querySelector('.ra-play')?.textContent ?? null,
  seek: document.querySelector('.ra-seek')?.value ?? null,
  ct: window.__lastAudio ? Number((window.__lastAudio.currentTime || 0).toFixed(3)) : null,
  paused: window.__lastAudio?.paused ?? null,
  ended: window.__lastAudio?.ended ?? null,
  rs: window.__lastAudio?.readyState ?? null,
  src: window.__lastAudio?.src ?? null,
});
</script></body></html>`;

const sleep = ms => new Promise(r => setTimeout(r, ms));

function startServer() {
  const metrics = { cueRequests: [], audioRequests: [], contextRequests: [] };
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    if (u.pathname === '/test.html') { res.writeHead(200, { 'Content-Type': 'text/html' }); return res.end(HTML); }
    if (u.pathname === '/api/read-aloud/settings') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({
        schemaVersion: 1, configured: true, key: { set: true, masked: '••••' },
        voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2',
        defaultModelId: 'eleven_multilingual_v2',
        voices: [{ id: 'v1', name: 'George' }, { id: 'v2', name: 'Aria' }],
        models: [], rewrite: { provider: null, model: null, thinking: null },
      }));
    }
    if (u.pathname === '/api/read-aloud/context') {
      metrics.contextRequests.push(u.search);
      res.writeHead(400, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ schemaVersion: 1, backend: 'read-aloud', status: 'schema', error: 'simulated context 400' }));
    }
    if (u.pathname === '/api/read-aloud/item') {
      const msg = u.searchParams.get('message');
      res.writeHead(200, { 'Content-Type': 'application/json' });
      if (msg === 'msg-400') {
        return res.end(JSON.stringify({
          schemaVersion: 1, backend: 'read-aloud', found: false,
          config: { configured: true, voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2', playbackRate: 1, chunkChars: 600 },
        }));
      }
      return res.end(JSON.stringify({
        schemaVersion: 1, backend: 'read-aloud', found: true, id: '0'.repeat(32),
        config: { configured: true, voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2', playbackRate: 1, chunkChars: 600 },
        item: {
          id: '0'.repeat(32), key: { backend: 'claude', conversation: 'conv-chrome-a', message: 'msg-saved', part: 'text' },
          sourceHash: 'a'.repeat(64), text: 'Part zero.\n\nPart one.\n\nPart two.',
          chunks: [
            { index: 0, text: 'Part zero.', chars: 10, cached: true, seconds: 0.65 },
            { index: 1, text: 'Part one.', chars: 9, cached: true, seconds: 0.65 },
            { index: 2, text: 'Part two.', chars: 9, cached: true, seconds: 0.65 },
          ],
          meta: { model: 'test', passes: 1 }, createdAt: 100, complete: true,
          voice: { voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2' },
        },
      }));
    }
    if (u.pathname === '/api/read-aloud/cue') {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        metrics.cueRequests.push(body);
        res.writeHead(200, { 'Content-Type': 'audio/wav', 'X-Read-Aloud-Seconds': '0.8', 'X-Read-Aloud-Cached': '1' });
        res.end(WAV_LEAD);
      });
      return;
    }
    if (u.pathname === '/api/read-aloud/audio') {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        const b = JSON.parse(body || '{}');
        metrics.audioRequests.push(b);
        const wav = WAV_PARTS[b.chunk] || WAV_PARTS[0];
        res.writeHead(200, { 'Content-Type': 'audio/wav', 'X-Read-Aloud-Seconds': '0.65', 'X-Read-Aloud-Cached': '1' });
        res.end(wav);
      });
      return;
    }
    const fp = path.join(STATIC, u.pathname.replace(/^\/+/, ''));
    if (fs.existsSync(fp) && fs.statSync(fp).isFile()) {
      const ct = fp.endsWith('.js') ? 'application/javascript' : fp.endsWith('.css') ? 'text/css' : 'text/plain';
      res.writeHead(200, { 'Content-Type': ct });
      return res.end(fs.readFileSync(fp));
    }
    res.writeHead(404);
    res.end('not found');
  });
  return { server, metrics };
}

async function withChrome(port, fn) {
  const debug = 11200 + Math.floor(Math.random() * 500);
  const chrome = spawn('bash', [
    path.join(REPO, 'scripts/headless_chrome.sh'), '--full-chrome',
    '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--autoplay-policy=user-gesture-required',
    '--remote-debugging-port=' + debug, 'about:blank',
  ], { stdio: 'ignore' });
  let ws;
  try {
    let target = null;
    for (let i = 0; i < 80 && !target; i++) {
      await sleep(100);
      try {
        const list = await (await fetch('http://127.0.0.1:' + debug + '/json')).json();
        target = list.find(t => t.type === 'page');
      } catch (_) {}
    }
    if (!target) throw new Error('Chrome CDP target did not appear');
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise(r => ws.addEventListener('open', r, { once: true }));
    let seq = 0;
    const pending = new Map();
    ws.addEventListener('message', e => {
      const x = JSON.parse(e.data), p = pending.get(x.id);
      if (p) { pending.delete(x.id); x.error ? p.reject(new Error(JSON.stringify(x.error))) : p.resolve(x.result); }
    });
    const call = (method, params = {}) => new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
    const evalJS = async expr => {
      const r = await call('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
      return r.result?.value;
    };
    const cdpClick = async selector => {
      const box = await evalJS(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return null;
        el.scrollIntoView({ block: 'center' });
        const r = el.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
      })()`);
      if (!box || box.w === 0 || box.h === 0) throw new Error('selector not clickable: ' + selector);
      await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box.x, y: box.y });
      await call('Input.dispatchMouseEvent', { type: 'mousePressed', x: box.x, y: box.y, button: 'left', clickCount: 1 });
      await call('Input.dispatchMouseEvent', { type: 'mouseReleased', x: box.x, y: box.y, button: 'left', clickCount: 1 });
    };
    await call('Page.enable');
    await call('Runtime.enable');
    await call('Page.navigate', { url: `http://127.0.0.1:${port}/test.html` });
    await sleep(500);
    return await fn({ evalJS, cdpClick });
  } finally {
    try { ws?.close(); } catch (_) {}
    try { chrome.kill(); } catch (_) {}
  }
}

async function main() {
  const { receipt } = parseArgs(process.argv);
  const { server, metrics } = startServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const checks = [];
  const record = async (name, fn) => {
    try {
      const detail = await fn();
      checks.push({ name, passed: true, detail });
      console.log('PASS', name);
    } catch (err) {
      checks.push({ name, passed: false, error: err.message || String(err) });
      console.error('FAIL', name, '-', err.message || String(err));
    }
  };

  try {
    await withChrome(port, async ({ evalJS, cdpClick }) => {
      // 1. Open saved 3-part reading via CDP click, dispatch pageshow DURING active lead-in cue,
      //    verify cue survives pageshow and all 3 parts auto-advance to Finished.
      await record('pageshow_preserves_active_cue_and_3_parts_advance', async () => {
        await cdpClick('#open-saved');
        let cueStarted = null;
        const cueDeadline = Date.now() + 2500;
        while (Date.now() < cueDeadline) {
          const s = await evalJS('window.__snap()');
          if (s.src && s.src.startsWith('blob:') && s.paused === false) { cueStarted = s; break; }
          await sleep(40);
        }
        assert.ok(cueStarted, 'lead-in cue started playing');
        // Dispatch pageshow while lead-in cue is actively playing
        const afterPageshow = await evalJS(`(() => {
          const beforeSrc = window.__lastAudio.src;
          window.dispatchEvent(new Event('pageshow'));
          return { sameSrc: window.__lastAudio.src === beforeSrc, paused: window.__lastAudio.paused };
        })()`);
        assert.equal(afterPageshow.sameSrc, true, 'pageshow must NOT swap away active cue');
        assert.equal(afterPageshow.paused, false, 'pageshow must NOT pause active cue');

        // Wait for all 3 parts to advance automatically to Finished
        const seenIdx = new Set();
        let finishedSnap = null;
        const deadline = Date.now() + 8000;
        while (Date.now() < deadline) {
          await sleep(120);
          const s = await evalJS('window.__snap()');
          if (s.idx !== null) seenIdx.add(s.idx);
          if (s.st && s.st.startsWith('Finished')) { finishedSnap = s; break; }
        }
        assert.ok(finishedSnap, 'reached Finished');
        assert.equal(finishedSnap.idx, 2, 'finished on part 2 (index 2)');
        assert.ok(seenIdx.has(0) && seenIdx.has(1) && seenIdx.has(2), 'played all 3 parts: ' + JSON.stringify([...seenIdx]));
        return { afterPageshow, seenIdx: [...seenIdx], finishedSnap };
      });

      // 2. Voice <select> DOM stability across 250ms ticks
      await record('voice_select_stable_across_ticks', async () => {
        const res = await evalJS(`(async () => {
          const sel = document.querySelector('.ra-voice');
          const firstOpt = sel && sel.options[0];
          await new Promise(r => setTimeout(r, 650));
          return { hadOpt: !!firstOpt, sameNode: !!firstOpt && sel.options[0] === firstOpt };
        })()`);
        assert.equal(res.hadOpt, true, 'voice select populated');
        assert.equal(res.sameNode, true, 'voice option node survived 250ms ticks without DOM rebuild');
        return res;
      });

      // 3. Play-after-Finished
      await record('play_after_finished', async () => {
        await cdpClick('.ra-play');
        await sleep(300);
        const s = await evalJS('window.__snap()');
        assert.equal(s.playing, true, 'Play restarted after Finished');
        assert.equal(s.idx, 0);
        return s;
      });

      // 4. -10s near start clamps to 0:00
      await record('minus_10s_clamps_to_zero', async () => {
        await cdpClick('.ra-back');
        await sleep(200);
        const s = await evalJS('window.__snap()');
        assert.match(s.tm, /^0:00 \//, 'time clamped to 0:00: ' + s.tm);
        assert.equal(s.playing, true);
        return s;
      });

      // 5. Block tap (part 2) starts there
      await record('tap_block_2_starts_there', async () => {
        await cdpClick('.ra-chunk[data-index="2"]');
        await sleep(220);
        const s = await evalJS('window.__snap()');
        assert.equal(s.idx, 2, 'tapped block 2 started at index 2');
        assert.equal(s.playing, true);
        return s;
      });

      // 6. +10s near end clamps to Finished, and +10s while Finished is a no-op
      await record('plus_10s_clamps_to_finished_and_noop_after', async () => {
        await cdpClick('.ra-forward');
        await sleep(250);
        const s1 = await evalJS('window.__snap()');
        assert.match(s1.st, /^Finished/, '+10s near end reached Finished: ' + s1.st);
        await cdpClick('.ra-forward');
        await sleep(200);
        const s2 = await evalJS('window.__snap()');
        assert.match(s2.st, /^Finished/, '+10s while Finished stays Finished');
        assert.equal(s2.playing, false);
        return { s1, s2 };
      });

      // 7. Play-after-simulated-ended-wedge (audio.ended === true while P.ended === false)
      await record('play_recovers_from_simulated_ended_wedge', async () => {
        // Start from part 0
        await cdpClick('.ra-chunk[data-index="0"]');
        await sleep(200);
        // Simulate missed onended: suppress onended once, seek to end so real HTMLAudioElement reaches ended=true
        const wedged = await evalJS(`(async () => {
          const a = window.__lastAudio;
          const origEnded = a.onended;
          a.onended = null;
          a.currentTime = Math.max(0, (a.duration || 0.65) - 0.02);
          for (let i = 0; i < 40 && !a.ended; i++) await new Promise(r => setTimeout(r, 30));
          a.onended = origEnded;
          return { ended: a.ended, paused: a.paused, idx: window.__view.player.index, st: document.querySelector('.ra-state')?.textContent };
        })()`);
        assert.equal(wedged.ended, true, 'real audio element reached ended=true');
        assert.equal(wedged.idx, 0, 'still on part 0 because onended was missed');
        // Now tap Play (.ra-play): must recover and advance to part 1 instead of staying dead
        await cdpClick('.ra-play');
        await sleep(300);
        const recovered = await evalJS('window.__snap()');
        assert.ok(recovered.idx >= 1, 'Play recovered out of ended wedge into part 1+: ' + JSON.stringify(recovered));
        assert.equal(recovered.playing, true, 'Play is actively playing after wedge recovery');
        return { wedged, recovered };
      });

      // 8. Deferred beginLead on /context 400 -> zero /cue requests
      await record('deferred_begin_lead_zero_cue_on_context_400', async () => {
        await cdpClick('.ra-close');
        await sleep(150);
        const cuesBefore = metrics.cueRequests.length;
        await cdpClick('#open-ctx400');
        await sleep(600);
        const s = await evalJS('window.__snap()');
        const cuesAfter = metrics.cueRequests.length;
        assert.match(s.st, /simulated context 400/, 'context 400 surfaced in status: ' + s.st);
        assert.equal(cuesAfter - cuesBefore, 0, 'failed /context must bill ZERO /api/read-aloud/cue requests');
        return { cuesAdded: cuesAfter - cuesBefore, status: s.st };
      });
    });
  } finally {
    server.close();
  }

  const passed = checks.filter(c => c.passed).length;
  const failed = checks.filter(c => !c.passed).length;
  const payload = {
    suite: 'read-aloud-player-chrome',
    timestamp: new Date().toISOString(),
    passed,
    failed,
    total: checks.length,
    checks,
  };
  fs.mkdirSync(path.dirname(receipt), { recursive: true });
  fs.writeFileSync(receipt, JSON.stringify(payload, null, 2) + '\n', 'utf8');
  console.log(`SUMMARY: ${passed}/${checks.length} passed, ${failed} failed · receipt: ${receipt}`);
  if (failed > 0) process.exitCode = 1;
}

main().catch(err => {
  console.error('CHROME_TEST_ERROR:', err);
  process.exit(1);
});
