#!/usr/bin/env node
// Real headless Chrome composition and phone-View tests for Piece (b) of the Read Aloud specification.
// Launches real Chromium through scripts/headless_chrome.sh --full-chrome with
// --autoplay-policy=user-gesture-required, serves real index.html, sessions.html, glimpse.html, m.html,
// real /v2/* and real /nexus-md/* assets from local checkouts, local WAV blobs, zero live ElevenLabs,
// and never touches the running App on port 9911.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { getMetadata } = require('./_app_metadata_fixture.cjs');

const REPO = path.resolve(__dirname, '../..');
const STATIC = path.join(REPO, 'transcription-pane/static');
const V2_STATIC = path.join(REPO, 'manager-v2/static');
const DEFAULT_RECEIPT = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/read-aloud-b/chrome-view-receipt.json';

function nexusMdRoot() {
  if (process.env.NEXUS_MD_CHECKOUT) {
    return path.join(process.env.NEXUS_MD_CHECKOUT, 'workflowy-glimpse-cache');
  }
  const sibling = path.resolve(REPO, '../workflowy-nexus-mcp-tools/workflowy-glimpse-cache');
  if (fs.existsSync(path.join(sibling, 'glimpse-md-render.js'))) return sibling;
  return '/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/workflowy-glimpse-cache';
}

function parseArgs(argv) {
  let receipt = DEFAULT_RECEIPT;
  let only = null;
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === '--receipt' && argv[i + 1]) receipt = argv[++i];
    else if (argv[i] === '--only' && argv[i + 1]) only = argv[++i];
  }
  return { receipt, only };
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

const WAV_LONG = makeWav(6.0, 440);
const WAV_CUE = makeWav(0.35, 330);
const sleep = ms => new Promise(r => setTimeout(r, ms));

const SID = 'cc-11111111-1111-4111-8111-111111111111';
const TURN_SUBJECT = SID + '@assistant-1';
const AP_UUID = '11112222-3333-4444-5555-666677778888';
const AP_MD = '# Piece B Anchor Point\n\nThis is a short single Anchor Point rendered in View for read-aloud testing.';
const MANAGER = {
  id: SID,
  engine: 'claude',
  runtime: 'claude',
  role: 'manager',
  is_manager: true,
  is_primary: true,
  seat: 'role:primary',
  state: 'open',
  live_state: 'idle',
  process: 'alive',
  turn: 'idle',
  title: 'Manager-Session-Fixture',
  display_name: 'Manager-Session-Fixture',
  generation: 1,
  turn_live: false,
  model: 'claude-opus-5-6',
  context: { state: 'unknown' },
  created_at: 1794050000,
};
const TURN = {
  seq: 1,
  subject: TURN_SUBJECT,
  item_key: 'item:claude:' + TURN_SUBJECT,
  role: 'assistant',
  text: 'Here is a Chat message ready to be read aloud on the desktop.',
  ts: 1794050100000,
  engine: 'claude',
  runtime: 'claude',
  session_id: SID,
  reply_source: { archived: false, title: 'Manager-Session-Fixture' },
  tools: [],
  thinking: null,
};

function mimeFor(fp) {
  if (fp.endsWith('.html')) return 'text/html; charset=utf-8';
  if (fp.endsWith('.js') || fp.endsWith('.mjs')) return 'application/javascript; charset=utf-8';
  if (fp.endsWith('.css')) return 'text/css; charset=utf-8';
  if (fp.endsWith('.json') || fp.endsWith('.webmanifest')) return 'application/json; charset=utf-8';
  if (fp.endsWith('.woff2')) return 'font/woff2';
  if (fp.endsWith('.woff')) return 'font/woff';
  if (fp.endsWith('.ttf')) return 'font/ttf';
  if (fp.endsWith('.svg')) return 'image/svg+xml';
  if (fp.endsWith('.png')) return 'image/png';
  return 'application/octet-stream';
}

function startServer() {
  const metadataBytes = Buffer.from(JSON.stringify(getMetadata()));
  const nexusRoot = nexusMdRoot();
  const state = {
    metadataDelayMs: 0,
    contextRequests: [],
    itemRequests: [],
    audioRequests: [],
    cueRequests: [],
    metadataRequests: [],
  };

  const json = (res, data, status = 200) => {
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(data));
  };

  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const pathname = u.pathname;

    if (pathname === '/api/app/metadata') {
      const ref = req.headers.referer || '';
      const isFrame = /\/(sessions|glimpse\.html)/.test(ref);
      const delay = isFrame ? state.metadataDelayMs : 0;
      state.metadataRequests.push({ ref, isFrame, delay, at: Date.now() });
      const send = () => {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        res.end(metadataBytes);
      };
      if (delay > 0) setTimeout(send, delay);
      else send();
      return;
    }
    if (pathname === '/api/v2/managers') return json(res, { ok: true, available: true, managers: [MANAGER] });
    if (pathname === '/api/v2/sessions/' + SID) return json(res, { ok: true, session: MANAGER });
    if (pathname === '/api/v2/sessions/' + SID + '/turns') {
      return json(res, { ok: true, session: MANAGER, engine: 'claude', copy: 'live', turns: [TURN], turn_count: 1, rev: 1, reset_epoch: 0 });
    }
    if (pathname === '/api/v2/programs') return json(res, { ok: true, programs: [], recent_sessions: [MANAGER], freestanding_sessions: [] });
    if (pathname === '/api/v2/marks') return json(res, { ok: true, sessions: {}, session_id: null, session: {}, turns: {}, tag_defs: [] });
    if (pathname === '/api/v2/rounds') return json(res, { ok: true, rounds: [], tag_defs: [] });
    if (pathname === '/api/away/status') {
      return json(res, { ok: true, data: { mode: 'not_holding', revision: 1, report: null, held_count: 0, unit: { ok: true, active_state: 'inactive' }, writers: { ok: true, data: [] } } });
    }
    if (pathname === '/api/claude/accounts') {
      return json(res, { schemaVersion: 1, backend: 'claude', available: true, selected: { label: 'personal', identity: { email: 'fixture@invalid' } }, accounts: [{ label: 'personal', enrolled: true }], operation: null });
    }
    if (pathname === '/api/claude/account-switch') return json(res, { schemaVersion: 1, backend: 'claude', operation: null });
    if (pathname === '/api/chatgpt/accounts') {
      return json(res, { schemaVersion: 1, backend: 'chatgpt-accounts', available: true, active: { known: true, credential_id: 'fixture', credential_label: 'Fixture' }, accounts: [], operation: null });
    }
    if (pathname === '/api/usage') return json(res, { schemaVersion: 1, backend: 'usage', generated_at: Date.now() / 1000, saved_error: null, accounts: [], providers: [] });
    if (pathname === '/api/claude/launch-defaults') return json(res, { schemaVersion: 1, backend: 'claude', name: 'Manager-Session-Fixture', model: 'claude-opus-5-6', effort: 'high' });
    if (pathname === '/api/claude/first-messages') return json(res, { schemaVersion: 1, backend: 'claude', manager: 'Hello', subSession: 'Sub' });
    if (pathname === '/api/standing-agents') return json(res, { ok: true, agents: [] });
    if (pathname === '/api/tool-selection') return json(res, { epoch: 'fixture', revision: 0, selection: null });
    if (pathname === '/api/backup-warning' || pathname === '/api/native-warning' || pathname === '/api/claude-renewal') {
      return json(res, { ok: true, warning: null, warnings: [] });
    }

    if (pathname === '/api/glimpse/catalog') {
      return json(res, { schemaVersion: 1, docks: [], groups: [], errors: [] });
    }
    if (pathname === '/api/glimpse/refresh-activity') {
      return json(res, { schemaVersion: 1, brokerInstance: null, availability: 'unavailable', source: null, receivedAt: null, ageMsUpperBound: null, freshForMs: 5000, facts: null });
    }
    if (pathname === '/api/view/roots') {
      return json(res, { schemaVersion: 1, roots: [], limit: 20 });
    }
    if (pathname === '/api/glimpse/render') {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        const parsed = JSON.parse(body || '{}');
        json(res, {
          schemaVersion: 1,
          markdown: AP_MD,
          bytes: Buffer.byteLength(AP_MD, 'utf8'),
          renderedAt: '2026-12-22T09:00:00Z',
          request: parsed.render_request || parsed,
          view_resolution: {
            kind: 'node',
            canonical_handle: AP_UUID,
            title: 'Piece B Anchor Point',
            description: 'Short AP for Piece (b)',
            render_scope: { kind: 'node' },
          },
          rows: [{ uuid: AP_UUID, name: 'Piece B Anchor Point', modified: 1794050000 }],
          notices: [],
        });
      });
      return;
    }

    if (pathname === '/api/read-aloud/settings') {
      return json(res, {
        schemaVersion: 1, configured: true, key: { set: true, masked: '••••' },
        voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2',
        defaultModelId: 'eleven_multilingual_v2',
        voices: [{ id: 'v1', name: 'George' }],
        models: [], rewrite: { provider: null, model: null, thinking: null },
      });
    }
    if (pathname === '/api/read-aloud/context') {
      state.contextRequests.push(u.search);
      return json(res, { schemaVersion: 1, backend: 'claude', text: '', bytes: 0, turns: 0, source: 'claude' });
    }
    if (pathname === '/api/read-aloud/item') {
      const backend = u.searchParams.get('backend');
      const conversation = u.searchParams.get('conversation');
      const message = u.searchParams.get('message');
      const part = u.searchParams.get('part') || 'text';
      state.itemRequests.push({ backend, conversation, message, part });
      const id = (backend === 'view' ? 'v' : 'c').repeat(32);
      const spoken = backend === 'view'
        ? 'This is a short single Anchor Point rendered in View for read-aloud testing.'
        : 'Here is a Chat message ready to be read aloud on the desktop.';
      return json(res, {
        schemaVersion: 1, backend: 'read-aloud', found: true, id,
        config: { configured: true, voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2', playbackRate: 1, chunkChars: 600 },
        item: {
          id,
          key: { backend, conversation, message, part },
          sourceHash: (backend === 'view' ? 'b' : 'a').repeat(64),
          text: spoken,
          chunks: [{ index: 0, text: spoken, chars: spoken.length, cached: true, seconds: 6.0 }],
          meta: { model: 'fixture', passes: 1 },
          createdAt: 1794050200,
          complete: true,
          voice: { voiceId: 'v1', voiceName: 'George', modelId: 'eleven_multilingual_v2' },
        },
      });
    }
    if (pathname === '/api/read-aloud/cue') {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        state.cueRequests.push(body);
        res.writeHead(200, { 'Content-Type': 'audio/wav', 'X-Read-Aloud-Seconds': '0.35', 'X-Read-Aloud-Cached': '1' });
        res.end(WAV_CUE);
      });
      return;
    }
    if (pathname === '/api/read-aloud/audio') {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        state.audioRequests.push(JSON.parse(body || '{}'));
        res.writeHead(200, { 'Content-Type': 'audio/wav', 'X-Read-Aloud-Seconds': '6.0', 'X-Read-Aloud-Cached': '1' });
        res.end(WAV_LONG);
      });
      return;
    }

    // HTML page routes matching server.py
    let filePath = null;
    if (pathname === '/' || pathname === '/index.html') filePath = path.join(STATIC, 'index.html');
    else if (pathname === '/m' || pathname === '/m.html') filePath = path.join(STATIC, 'm.html');
    else if (pathname === '/sessions' || pathname === '/sessions.html') filePath = path.join(STATIC, 'sessions.html');
    else if (pathname === '/v2/tag-filter.js') filePath = path.join(STATIC, 'tag-filter.js');
    else if (pathname.startsWith('/v2/')) filePath = path.join(V2_STATIC, pathname.slice('/v2/'.length));
    else if (pathname.startsWith('/nexus-md/')) filePath = path.join(nexusRoot, pathname.slice('/nexus-md/'.length));
    else filePath = path.join(STATIC, pathname.replace(/^\/+/, ''));

    if (filePath && fs.existsSync(filePath) && fs.statSync(filePath).isFile()) {
      res.writeHead(200, { 'Content-Type': mimeFor(filePath) });
      res.end(fs.readFileSync(filePath));
      return;
    }
    if (pathname.startsWith('/api/')) return json(res, { ok: false, error: 'unmocked api ' + pathname }, 404);
    res.writeHead(404);
    res.end('not found: ' + pathname);
  });

  return { server, state };
}

async function withChrome(fn) {
  const debug = 11800 + Math.floor(Math.random() * 500);
  const chrome = spawn('bash', [
    path.join(REPO, 'scripts/headless_chrome.sh'), '--full-chrome',
    '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--window-size=1400,1000',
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
      if (r.exceptionDetails) {
        const msg = r.exceptionDetails.exception?.description || r.exceptionDetails.text || JSON.stringify(r.exceptionDetails);
        throw new Error(msg);
      }
      return r.result?.value;
    };
    const waitFor = async (expr, label, timeoutMs = 8000) => {
      const deadline = Date.now() + timeoutMs;
      let last = null;
      while (Date.now() < deadline) {
        last = await evalJS(expr);
        if (last) return last;
        await sleep(50);
      }
      throw new Error('Timeout waiting for ' + label + ' (last=' + JSON.stringify(last) + ')');
    };
    const cdpClickPoint = async (x, y) => {
      await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
      await call('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
      await call('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
    };
    const cdpPressEscape = async () => {
      await call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
      await call('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
    };
    await call('Page.enable');
    await call('Runtime.enable');
    // Instrument window.Audio in EVERY frame (top + nested iframes) so we observe EVERY Audio element across the tab.
    await call('Page.addScriptToEvaluateOnNewDocument', {
      source: `(() => {
        const RealAudio = window.Audio;
        const registry = (() => {
          try { return window.top.__allAudios || (window.top.__allAudios = []); }
          catch (_) { return window.__allAudios || (window.__allAudios = []); }
        })();
        window.Audio = function(...args) {
          const a = new RealAudio(...args);
          registry.push({
            audio: a,
            originPath: location.pathname,
            frameId: window.frameElement ? window.frameElement.id : 'top',
          });
          return a;
        };
        window.Audio.prototype = RealAudio.prototype;
      })();`,
    });
    return await fn({ call, evalJS, waitFor, cdpClickPoint, cdpPressEscape });
  } finally {
    try { ws?.close(); } catch (_) {}
    try { chrome.kill(); } catch (_) {}
  }
}

async function main() {
  const { receipt, only } = parseArgs(process.argv);
  const { server, state } = startServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const baseUrl = `http://127.0.0.1:${port}`;
  const checks = [];

  const runCheck = async (name, fn) => {
    if (only && !name.includes(only)) return;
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
    await withChrome(async ({ call, evalJS, waitFor, cdpClickPoint, cdpPressEscape }) => {
      // Helper: compute viewport-space coordinates for an element inside a chain of iframe selectors.
      const pointFor = async (frameSelectors, targetSelector) => {
        const box = await evalJS(`(() => {
          let doc = document, ox = 0, oy = 0;
          for (const fsel of ${JSON.stringify(frameSelectors)}) {
            const f = doc.querySelector(fsel);
            if (!f) return { err: 'missing frame ' + fsel };
            const fr = f.getBoundingClientRect();
            if (fr.width === 0 || fr.height === 0) return { err: 'hidden frame ' + fsel };
            ox += fr.left; oy += fr.top;
            doc = f.contentDocument;
            if (!doc) return { err: 'no contentDocument ' + fsel };
          }
          const el = doc.querySelector(${JSON.stringify(targetSelector)});
          if (!el) return { err: 'missing target ' + ${JSON.stringify(targetSelector)} };
          el.scrollIntoView({ block: 'center', inline: 'center' });
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return { err: 'zero-size target ' + ${JSON.stringify(targetSelector)} + ' hidden=' + el.hidden };
          return { x: ox + r.left + r.width / 2, y: oy + r.top + r.height / 2, w: r.width, h: r.height };
        })()`);
        if (box?.err) throw new Error(box.err);
        return box;
      };

      const audioSnapshot = () => evalJS(`(() => {
        const list = (window.top.__allAudios || []).map((e, i) => ({
          i, frameId: e.frameId, originPath: e.originPath,
          paused: e.audio.paused, ended: e.audio.ended,
          src: e.audio.src ? e.audio.src.slice(0, 32) : '',
          ct: Number((e.audio.currentTime || 0).toFixed(2)),
        }));
        const playing = list.filter(a => !a.paused && !a.ended && a.src && !a.src.startsWith('data:'));
        const sf = document.getElementById('claude-sessions-frame');
        return {
          totalAudios: list.length,
          playingCount: playing.length,
          playing,
          topHasOverlay: !!document.querySelector('.ra-overlay'),
          sessionsHasOverlay: !!sf?.contentDocument?.querySelector('.ra-overlay'),
          topCurrent: !!window.opcReadAloud?.current,
          sessionsCurrent: !!sf?.contentWindow?.opcReadAloud?.current,
        };
      })()`);

      // =========================================================================
      // TEST 1: Desktop composition (Claude Chat -> renderClaudeLayout(false) -> OpenCode View -> reverse -> Claude View)
      //         + Gap 2 (Escape in OpenCode mode)
      // =========================================================================
      await runCheck('desktop_composition_single_player_and_escape', async () => {
        state.metadataDelayMs = 0;
        state.contextRequests.length = 0;
        state.itemRequests.length = 0;
        await call('Emulation.setDeviceMetricsOverride', { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
        await call('Page.navigate', { url: baseUrl + '/index.html' });
        await waitFor(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          return !!window.opcReadAloud && !!window.renderClaudeLayout && !!sf?.contentWindow?.opcDesktopView
            && !!sf?.contentWindow?.opcSidebar?.openRunning;
        })()`, 'index.html + sessions.html booted', 12000);
        await evalJS(`document.getElementById('claude-sessions-frame').contentWindow.opcSidebar.openRunning(${JSON.stringify('s:' + SID)});`);
        await waitFor(`!!document.getElementById('claude-sessions-frame')?.contentDocument?.querySelector('.v2-aloud-btn')`,
          'V2 conversation turn 🔊 button rendered', 10000);

        // Turn off lead-ins so the 6-second body WAV plays immediately and deterministically.
        await evalJS(`localStorage.setItem('pane_read_aloud_lead_ins_v1', 'off');`);

        // 1a. Click Chat's 🔊 in Claude mode (#claude-sessions-frame)
        const chatPt = await pointFor(['#claude-sessions-frame'], '.v2-aloud-btn');
        await cdpClickPoint(chatPt.x, chatPt.y);
        await waitFor(`(() => {
          const playing = (window.top.__allAudios || []).filter(e => !e.audio.paused && !e.audio.ended && e.audio.src.startsWith('blob:'));
          return playing.length >= 1;
        })()`, 'Chat reading actively playing', 6000);
        const snapChat = await audioSnapshot();
        assert.equal(snapChat.playingCount, 1, 'exactly 1 audio playing after Chat 🔊: ' + JSON.stringify(snapChat));
        assert.equal(snapChat.sessionsHasOverlay, true, 'Claude Chat .ra-overlay mounts inside sessions.html');
        assert.equal(snapChat.topCurrent, true, 'index.html opcReadAloud owns embedded Chat reading');
        assert.equal(snapChat.sessionsCurrent, false, 'sessions.html local opcReadAloud must NOT own embedded Chat reading');

        // 1b. Switch to OpenCode layout (hides #claude-sessions-frame; does NOT close Chat yet)
        await evalJS(`window.renderClaudeLayout(false);`);
        await sleep(100);
        const snapHidden = await audioSnapshot();
        assert.equal(snapHidden.playingCount, 1, 'Chat still plays right after layout switch before View opens');

        // 1c. Open View in OpenCode mode (#desktop-view-frame inside #view-sheet) on one Anchor Point
        await evalJS(`window.opcOpenInView('[ap:TESTAP]');`);
        await waitFor(`(() => {
          const vf = document.getElementById('desktop-view-frame');
          return vf?.contentWindow?.opcGlimpseView?.state?.held?.resolution?.kind === 'node';
        })()`, 'OpenCode View rendered single Anchor Point', 8000);
        const openCodeBtnState = await evalJS(`(() => {
          const btn = document.getElementById('desktop-view-frame')?.contentDocument?.getElementById('g-aloud');
          return { exists: !!btn, hidden: btn ? btn.hidden : null };
        })()`);
        assert.equal(openCodeBtnState.exists, true, 'OpenCode View #g-aloud must exist');
        assert.equal(openCodeBtnState.hidden, false, 'OpenCode View #g-aloud must be visible on single Anchor Point');

        // 1d. Click View's #g-aloud via trusted CDP click
        const ctxBeforeView = state.contextRequests.length;
        const viewPt = await pointFor(['#desktop-view-frame'], '#g-aloud');
        await cdpClickPoint(viewPt.x, viewPt.y);
        await waitFor(`(() => {
          return !!document.querySelector('.ra-overlay')
            && (window.top.__allAudios || []).filter(e => !e.audio.paused && !e.audio.ended && e.audio.src.startsWith('blob:')).length === 1;
        })()`, 'OpenCode View reading playing and closing hidden Chat reading', 6000);

        const snapView = await audioSnapshot();
        assert.equal(snapView.playingCount, 1, 'EXACTLY ONE playing Audio after Chat -> layout switch -> View: ' + JSON.stringify(snapView));
        assert.equal(snapView.sessionsHasOverlay, false, 'hidden Chat reading .ra-overlay was closed');
        assert.equal(snapView.topHasOverlay, true, 'OpenCode View .ra-overlay is visible on index.html');
        assert.equal(snapView.topCurrent, true, 'index.html owns the View reading');
        assert.equal(state.contextRequests.length - ctxBeforeView, 0, 'View reading made ZERO /context calls');
        const viewItemReq = state.itemRequests.find(r => r.backend === 'view');
        assert.ok(viewItemReq && /^doc-[0-9a-f]{16}$/.test(viewItemReq.conversation) && /^sec-[0-9a-f]{24}$/.test(viewItemReq.message),
          'View reading used view/doc-/sec- key: ' + JSON.stringify(viewItemReq));
        const viewContentsHidden = await evalJS(`document.querySelector('.ra-overlay .ra-contents-sheet')?.hidden`);
        assert.equal(viewContentsHidden, true, 'short 1-section Anchor Point started immediately (Contents sheet hidden)');

        // 1e. Gap 2 check: Escape while player is open over OpenCode #view-sheet must close ONLY the player, NOT #view-sheet
        await cdpPressEscape();
        await sleep(150);
        const afterEsc = await evalJS(`({
          overlayGone: !document.querySelector('.ra-overlay'),
          viewSheetStillOpen: document.getElementById('view-sheet')?.hidden === false,
        })`);
        assert.equal(afterEsc.overlayGone, true, 'Escape closed Read Aloud overlay');
        assert.equal(afterEsc.viewSheetStillOpen, true, 'Gap 2: Escape must NOT close #view-sheet together with the player');

        // 1f. Reverse: play OpenCode View again, then switch back to Claude mode and trigger Chat 🔊 while View is still playing
        const viewPt2 = await pointFor(['#desktop-view-frame'], '#g-aloud');
        await cdpClickPoint(viewPt2.x, viewPt2.y);
        await waitFor(`!!document.querySelector('.ra-overlay') && (window.top.__allAudios || []).some(e => !e.audio.paused && e.audio.src.startsWith('blob:'))`,
          'View reading restarted before reverse switch', 6000);
        await evalJS(`document.getElementById('view-sheet').hidden = true; window.renderClaudeLayout(true);`);
        await sleep(150);
        // Trigger Chat's 🔊 button while index.html's View overlay & audio are still live (a pointer click on viewport would hit the full-screen modal backdrop first)
        await evalJS(`document.getElementById('claude-sessions-frame').contentDocument.querySelector('.v2-aloud-btn').click();`);
        await waitFor(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          return !!sf?.contentDocument?.querySelector('.ra-overlay')
            && !document.querySelector('.ra-overlay')
            && (window.top.__allAudios || []).filter(e => !e.audio.paused && !e.audio.ended && e.audio.src.startsWith('blob:')).length === 1;
        })()`, 'reverse: Chat closed View reading and is sole playing Audio', 6000);
        const snapReverse = await audioSnapshot();
        assert.equal(snapReverse.playingCount, 1, 'reverse: exactly 1 playing Audio');
        assert.equal(snapReverse.topHasOverlay, false, 'reverse: OpenCode View overlay closed');
        assert.equal(snapReverse.sessionsHasOverlay, true, 'reverse: Claude Chat overlay open');
        assert.equal(snapReverse.sessionsCurrent, false, 'reverse: sessions local player still unused');

        // 1g. Claude-mode View (#desktop-view-frame inside #claude-sessions-frame): opening 🔊 closes Chat and plays via index.html
        await evalJS(`window.opcOpenInView('[ap:TESTAP]');`);
        await waitFor(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          const vf = sf?.contentDocument?.getElementById('desktop-view-frame');
          const btn = vf?.contentDocument?.getElementById('g-aloud');
          return !!btn && !btn.hidden && vf.contentWindow?.opcGlimpseView?.state?.held?.resolution?.kind === 'node';
        })()`, 'Claude-mode View #g-aloud visible on single Anchor Point', 8000);
        await evalJS(`document.getElementById('claude-sessions-frame').contentDocument.getElementById('desktop-view-frame').contentDocument.getElementById('g-aloud').click();`);
        await waitFor(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          const playing = (window.top.__allAudios || []).filter(e => !e.audio.paused && !e.audio.ended && e.audio.src.startsWith('blob:'));
          return playing.length === 1 && !!sf?.contentDocument?.querySelector('.ra-overlay')
            && window.opcReadAloud?.current?.spec?.backend === 'view';
        })()`, 'Claude-mode View reading replaced Chat in single index.html player', 6000);
        const snapClaudeView = await audioSnapshot();
        assert.equal(snapClaudeView.playingCount, 1, 'Claude-mode View: exactly 1 playing Audio');
        assert.equal(snapClaudeView.topCurrent, true, 'Claude-mode View owned by index.html');
        assert.equal(snapClaudeView.sessionsCurrent, false, 'Claude-mode View never uses sessions local player');

        return { snapChat, snapView, afterEsc, snapReverse, snapClaudeView };
      });

      // =========================================================================
      // TEST 2: Phone /m with View Expanded (#m-view-expand) AND View Maximized (#g-max / phoneViewMaximized)
      // =========================================================================
      await runCheck('phone_m_view_expanded_and_maximized', async () => {
        state.metadataDelayMs = 0;
        state.contextRequests.length = 0;
        state.itemRequests.length = 0;
        await call('Emulation.setDeviceMetricsOverride', { width: 428, height: 926, deviceScaleFactor: 2, mobile: true });
        await call('Page.navigate', { url: baseUrl + '/m' });
        await waitFor(`!!window.opcReadAloud && !!document.getElementById('m-view-glimpse') && typeof window.opcOpenInView === 'function'`,
          '/m page ready', 10000);
        await evalJS(`localStorage.setItem('pane_read_aloud_lead_ins_v1', 'off');`);

        // Open one Anchor Point in phone View
        await evalJS(`window.opcOpenInView('[ap:TESTAP]');`);
        await waitFor(`(() => {
          const vf = document.getElementById('m-glimpse-frame');
          return vf?.contentWindow?.opcGlimpseView?.state?.held?.resolution?.kind === 'node';
        })()`, '/m View rendered single Anchor Point', 8000);
        const phoneBtnState = await evalJS(`(() => {
          const btn = document.getElementById('m-glimpse-frame')?.contentDocument?.getElementById('g-aloud');
          return { exists: !!btn, hidden: btn ? btn.hidden : null };
        })()`);
        assert.equal(phoneBtnState.exists, true, '/m View #g-aloud must exist');
        assert.equal(phoneBtnState.hidden, false, '/m View #g-aloud must be visible on single Anchor Point');

        // Turn on View Expand (#m-view-expand)
        const expPt = await pointFor([], '#m-view-expand');
        await cdpClickPoint(expPt.x, expPt.y);
        await waitFor(`document.body.dataset.viewExpand === 'true'`, 'View Expand enabled', 3000);

        // Tap #g-aloud inside expanded #m-glimpse-frame
        const ctxBefore = state.contextRequests.length;
        const phoneAloudPt = await pointFor(['#m-glimpse-frame'], '#g-aloud');
        await cdpClickPoint(phoneAloudPt.x, phoneAloudPt.y);
        await waitFor(`(() => {
          const ov = document.querySelector('.ra-overlay .ra-panel');
          if (!ov) return false;
          const r = ov.getBoundingClientRect();
          const playing = (window.top.__allAudios || []).filter(e => !e.audio.paused && !e.audio.ended && e.audio.src.startsWith('blob:'));
          return r.width > 200 && r.height > 200 && playing.length === 1;
        })()`, '.ra-overlay visible over expanded View and playing', 6000);

        const expandSnap = await evalJS(`(() => {
          const ov = document.querySelector('.ra-overlay');
          const panel = document.querySelector('.ra-overlay .ra-panel');
          const r = panel.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return {
            viewExpand: document.body.dataset.viewExpand,
            composerHidden: document.getElementById('m-composer').getClientRects().length === 0,
            overlayVisible: ov.getClientRects().length > 0 && r.width > 200 && r.height > 200,
            overlayOnTop: hit === panel || panel.contains(hit),
            contentsHidden: document.querySelector('.ra-overlay .ra-contents-sheet')?.hidden,
          };
        })()`);
        assert.equal(expandSnap.viewExpand, 'true');
        assert.equal(expandSnap.composerHidden, true);
        assert.equal(expandSnap.overlayVisible, true, '.ra-overlay visible over expanded View');
        assert.equal(expandSnap.overlayOnTop, true, '.ra-overlay receives hits on top of expanded View');
        assert.equal(expandSnap.contentsHidden, true, '1-section Anchor Point started immediately on phone');
        assert.equal(state.contextRequests.length - ctxBefore, 0, 'zero /context calls on phone View');

        // Close player, also check phoneViewMaximized (View's own #g-max button)
        await evalJS(`document.querySelector('.ra-close')?.click();`);
        await waitFor(`!document.querySelector('.ra-overlay')`, 'player closed', 3000);
        const maxPt = await pointFor(['#m-glimpse-frame'], '#g-max');
        await cdpClickPoint(maxPt.x, maxPt.y);
        await waitFor(`document.body.dataset.viewMax === 'true'`, 'phoneViewMaximized active', 3000);
        const phoneAloudPt2 = await pointFor(['#m-glimpse-frame'], '#g-aloud');
        await cdpClickPoint(phoneAloudPt2.x, phoneAloudPt2.y);
        await waitFor(`(() => {
          const panel = document.querySelector('.ra-overlay .ra-panel');
          if (!panel) return false;
          const r = panel.getBoundingClientRect();
          return r.width > 200 && r.height > 200;
        })()`, '.ra-overlay visible over phoneViewMaximized View', 6000);
        const maxSnap = await evalJS(`(() => {
          const panel = document.querySelector('.ra-overlay .ra-panel');
          const r = panel.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return { viewMax: document.body.dataset.viewMax, overlayOnTop: hit === panel || panel.contains(hit) };
        })()`);
        assert.equal(maxSnap.viewMax, 'true');
        assert.equal(maxSnap.overlayOnTop, true, '.ra-overlay on top under phoneViewMaximized');
        return { expandSnap, maxSnap };
      });

      // =========================================================================
      // GAP 1 CHECK: 500ms delayed /api/app/metadata on #claude-sessions-frame, #desktop-view-frame, #m-glimpse-frame
      // =========================================================================
      await runCheck('gap1_delayed_metadata_500ms_attach', async () => {
        state.metadataDelayMs = 500;
        state.metadataRequests.length = 0;
        await call('Emulation.setDeviceMetricsOverride', { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
        await call('Page.navigate', { url: baseUrl + '/index.html' });

        // Observe whether iframe 'load' fires BEFORE deferred scripts create opcDesktopView / opcGlimpseView.
        await waitFor(`!!document.getElementById('claude-sessions-frame')`, 'index.html DOM parsed', 6000);
        await evalJS(`(() => {
          window.__gap1LoadObs = {};
          const sf = document.getElementById('claude-sessions-frame');
          sf.addEventListener('load', () => {
            window.__gap1LoadObs.sessionsLoadAt = Date.now();
            window.__gap1LoadObs.sessionsHadDesktopViewAtLoad = !!sf.contentWindow?.opcDesktopView;
            window.__gap1LoadObs.sessionsHadMetadataAtLoad = !!sf.contentWindow?.opcAppMetadata;
          });
          const vf = document.getElementById('desktop-view-frame');
          vf.addEventListener('load', () => {
            window.__gap1LoadObs.desktopViewLoadAt = Date.now();
            window.__gap1LoadObs.desktopViewHadGlimpseAtLoad = !!vf.contentWindow?.opcGlimpseView;
            window.__gap1LoadObs.desktopViewHadMetadataAtLoad = !!vf.contentWindow?.opcAppMetadata;
          });
        })()`);

        // Wait for #claude-sessions-frame deferred scripts to finish AFTER the 500ms metadata delay
        await waitFor(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          return !!window.opcReadAloud && !!sf?.contentWindow?.opcDesktopView && !!sf?.contentWindow?.opcSidebar?.openRunning;
        })()`, 'sessions frame booted after 500ms delayed /api/app/metadata', 12000);
        await evalJS(`localStorage.setItem('pane_read_aloud_lead_ins_v1', 'off');
          document.getElementById('claude-sessions-frame').contentWindow.opcSidebar.openRunning(${JSON.stringify('s:' + SID)});`);
        await waitFor(`!!document.getElementById('claude-sessions-frame')?.contentDocument?.querySelector('.v2-aloud-btn')`,
          'sessions frame V2 turn rendered after 500ms delayed metadata', 10000);

        const loadObs1 = await evalJS(`window.__gap1LoadObs`);
        // Click Chat 🔊 in embedded #claude-sessions-frame: MUST open via index.html's opcReadAloud even after 500ms delay!
        const chatPt = await pointFor(['#claude-sessions-frame'], '.v2-aloud-btn');
        await cdpClickPoint(chatPt.x, chatPt.y);
        await sleep(300);
        const sessionsCheck = await evalJS(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          return {
            topCurrent: !!window.opcReadAloud?.current,
            sessionsOverlay: !!sf?.contentDocument?.querySelector('.ra-overlay'),
            sessionsLocalCurrent: !!sf?.contentWindow?.opcReadAloud?.current,
          };
        })()`);

        // Open View in OpenCode mode with 500ms delayed /api/app/metadata on #desktop-view-frame
        await evalJS(`window.renderClaudeLayout(false); window.opcOpenInView('[ap:TESTAP]');`);
        await waitFor(`(() => {
          const vf = document.getElementById('desktop-view-frame');
          return !!vf?.contentWindow?.opcGlimpseView?.state?.held;
        })()`, 'desktop View rendered after 500ms delayed metadata', 12000);
        const loadObs2 = await evalJS(`window.__gap1LoadObs`);
        const viewCheck = await evalJS(`(() => {
          const vf = document.getElementById('desktop-view-frame');
          const btn = vf?.contentDocument?.getElementById('g-aloud');
          return {
            hasBtn: !!btn,
            btnHidden: btn?.hidden,
            spec: vf?.contentWindow?.opcGlimpseView?.readAloudSpecFor?.(vf.contentWindow.opcGlimpseView.state.held) || null,
          };
        })()`);

        // Same check on /m (#m-glimpse-frame) with 500ms delayed /api/app/metadata
        await call('Emulation.setDeviceMetricsOverride', { width: 428, height: 926, deviceScaleFactor: 2, mobile: true });
        await call('Page.navigate', { url: baseUrl + '/m' });
        await waitFor(`typeof window.opcOpenInView === 'function'`, '/m booted', 10000);
        await evalJS(`(() => {
          window.__gap1PhoneObs = {};
          const vf = document.getElementById('m-glimpse-frame');
          vf.addEventListener('load', () => {
            window.__gap1PhoneObs.phoneViewLoadAt = Date.now();
            window.__gap1PhoneObs.phoneViewHadGlimpseAtLoad = !!vf.contentWindow?.opcGlimpseView;
            window.__gap1PhoneObs.phoneViewHadMetadataAtLoad = !!vf.contentWindow?.opcAppMetadata;
          });
          window.opcOpenInView('[ap:TESTAP]');
        })()`);
        await waitFor(`(() => {
          const vf = document.getElementById('m-glimpse-frame');
          return !!vf?.contentWindow?.opcGlimpseView?.state?.held;
        })()`, '/m View rendered after 500ms delayed metadata', 12000);
        const phoneObs = await evalJS(`window.__gap1PhoneObs`);
        const phoneCheck = await evalJS(`(() => {
          const vf = document.getElementById('m-glimpse-frame');
          const btn = vf?.contentDocument?.getElementById('g-aloud');
          return {
            hasBtn: !!btn,
            btnHidden: btn?.hidden,
            spec: vf?.contentWindow?.opcGlimpseView?.readAloudSpecFor?.(vf.contentWindow.opcGlimpseView.state.held) || null,
          };
        })()`);

        const summary = { loadObs1, loadObs2, phoneObs, sessionsCheck, viewCheck, phoneCheck, delayedFetches: state.metadataRequests.filter(r => r.delay > 0).length };
        assert.equal(sessionsCheck.topCurrent, true, 'Gap 1: #claude-sessions-frame did not receive index.html opcReadAloud owner: ' + JSON.stringify(summary));
        assert.equal(sessionsCheck.sessionsOverlay, true, 'Gap 1: embedded Chat opened player despite 500ms metadata delay: ' + JSON.stringify(summary));
        assert.equal(sessionsCheck.sessionsLocalCurrent, false, 'Gap 1: embedded sessions must not fall back to local player: ' + JSON.stringify(summary));
        assert.equal(viewCheck.btnHidden, false, 'Gap 1: desktop #desktop-view-frame missed attachReadAloud: ' + JSON.stringify(summary));
        assert.equal(phoneCheck.btnHidden, false, 'Gap 1: /m #m-glimpse-frame missed attachReadAloud: ' + JSON.stringify(summary));

        // Reload check (rev 4): reload /m View iframe with 500ms delayed metadata -> still re-attaches and shows #g-aloud
        await evalJS(`(() => {
          const vf = document.getElementById('m-glimpse-frame');
          window.__phoneReloadDone = false;
          vf.addEventListener('load', () => { window.__phoneReloadDone = true; }, { once: true });
          vf.contentWindow.location.reload();
        })()`);
        await waitFor(`window.__phoneReloadDone && !!document.getElementById('m-glimpse-frame')?.contentWindow?.opcGlimpseView?.state?.held`,
          '/m View reloaded after 500ms delayed metadata', 12000);
        const phoneReloadHidden = await evalJS(`document.getElementById('m-glimpse-frame')?.contentDocument?.getElementById('g-aloud')?.hidden`);
        assert.equal(phoneReloadHidden, false, 'Gap 1 reload: /m #m-glimpse-frame re-attached after reload');

        // Reload check (rev 4): desktop #claude-sessions-frame and #desktop-view-frame with 500ms delayed metadata
        await call('Emulation.setDeviceMetricsOverride', { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
        await call('Page.navigate', { url: baseUrl + '/index.html' });
        await waitFor(`!!document.getElementById('claude-sessions-frame')?.contentWindow?.opcDesktopView`, 'desktop sessions booted before reload', 12000);
        await evalJS(`(() => {
          const sf = document.getElementById('claude-sessions-frame');
          window.__sessionsReloadDone = false;
          sf.addEventListener('load', () => { window.__sessionsReloadDone = true; }, { once: true });
          sf.contentWindow.location.reload();
        })()`);
        await waitFor(`window.__sessionsReloadDone && !!document.getElementById('claude-sessions-frame')?.contentWindow?.opcSidebar?.openRunning`,
          'desktop sessions reloaded after 500ms delayed metadata', 12000);
        await evalJS(`localStorage.setItem('pane_read_aloud_lead_ins_v1', 'off');
          document.getElementById('claude-sessions-frame').contentWindow.opcSidebar.openRunning(${JSON.stringify('s:' + SID)});`);
        await waitFor(`!!document.getElementById('claude-sessions-frame')?.contentDocument?.querySelector('.v2-aloud-btn')`,
          'reloaded sessions V2 turn rendered', 10000);
        const reloadChatPt = await pointFor(['#claude-sessions-frame'], '.v2-aloud-btn');
        await cdpClickPoint(reloadChatPt.x, reloadChatPt.y);
        await sleep(300);
        const sessionsReloadTop = await evalJS(`!!window.opcReadAloud?.current && !document.getElementById('claude-sessions-frame')?.contentWindow?.opcReadAloud?.current`);
        assert.equal(sessionsReloadTop, true, 'Gap 1 reload: #claude-sessions-frame re-attached to index.html owner after reload');

        // Open and reload OpenCode #desktop-view-frame with 500ms delayed metadata
        await evalJS(`window.renderClaudeLayout(false); window.opcOpenInView('[ap:TESTAP]');`);
        await waitFor(`!!document.getElementById('desktop-view-frame')?.contentWindow?.opcGlimpseView?.state?.held`,
          'OpenCode View rendered before reload', 12000);
        await evalJS(`(() => {
          const vf = document.getElementById('desktop-view-frame');
          window.__desktopViewReloadDone = false;
          vf.addEventListener('load', () => { window.__desktopViewReloadDone = true; }, { once: true });
          vf.contentWindow.location.reload();
        })()`);
        await waitFor(`window.__desktopViewReloadDone && !!document.getElementById('desktop-view-frame')?.contentWindow?.opcGlimpseView?.state?.held`,
          'OpenCode View reloaded after 500ms delayed metadata', 12000);
        const desktopViewReloadHidden = await evalJS(`document.getElementById('desktop-view-frame')?.contentDocument?.getElementById('g-aloud')?.hidden`);
        assert.equal(desktopViewReloadHidden, false, 'Gap 1 reload: OpenCode #desktop-view-frame re-attached after reload');

        return { ...summary, phoneReloadHidden, sessionsReloadTop, desktopViewReloadHidden };
      });
    });
  } finally {
    server.close();
  }

  const passed = checks.filter(c => c.passed).length;
  const failed = checks.filter(c => !c.passed).length;
  const payload = {
    suite: 'read-aloud-view-chrome',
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
  console.error('CHROME_VIEW_TEST_ERROR:', err);
  process.exit(1);
});
