// End-to-end proof of Dan's reported Reply -> record chunks -> Refine without sending ->
// select 1 block -> Send (1) route using ACTUAL production browser functions
// (reply.js, composer-core.js, composer.js, composer-view.js, app.js::deliverCoreReply/postSendBody/apiJson,
// m.js::phoneSendDelivery/sendBodyFor/apiJson) against THIS worktree's REAL transcription-pane/server.py
// Handler, fresh tmp Store, real Room, and real Mail(store) over real loopback HTTP.
// Dictation/Refine/block-writer calls are inert local fixtures; zero provider credits or live sends.
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const vm = require('node:vm');
const { page } = require('./dictation-scopes-fixture.cjs');

const WT_PANE = path.resolve(__dirname, '..');
const WT_ROOT = path.resolve(WT_PANE, '..');
const SID_444 = 'cc-800e5e88-ddad-46e2-8e38-b448f0693b40';
const SID_DELETED = 'cc-closed44-ddad-46e2-8e38-b448f0693b40';
const SID_OC_MGR = 'ses_ocreply444001';

const readStatic = name => fs.readFileSync(path.join(WT_PANE, 'static', name), 'utf8');

function pickPython() {
  if (process.env.OC_PY && fs.existsSync(process.env.OC_PY)) return process.env.OC_PY;
  const venvPy = path.join(os.homedir(), '.local/share/opencode-companion/test-venv/bin/python');
  if (fs.existsSync(venvPy)) return venvPy;
  return 'python3';
}

const PY_SERVER_HARNESS = `
import json, os, sys, threading
from http.server import ThreadingHTTPServer
from pathlib import Path

wt_pane = Path(sys.argv[1]).resolve()
wt_root = wt_pane.parent
tmp_dir = Path(sys.argv[2]).resolve()
for p in (str(wt_pane), str(wt_root / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["OC_ENGINE_DIR"] = str(tmp_dir / "engine")
os.environ["OC_ENGINE_SENDS"] = "off"
os.environ.pop("OC_STANDING_ROLES", None)

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt.algorithms import RSAAlgorithm
import time

from cloudflare_access import AccessVerifier
from engine import identity, room as room_mod
from engine.app import schema as app_schema
from engine.mark import schema as mark_schema
from engine.msg import vocab
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import process as state_process, schema as state_schema
from engine.store import Store
import server

for var in identity.SESSION_ENV_VARS:
    os.environ.pop(var, None)

cfg = tmp_dir / "f4_ownership.toml"
cfg.write_text(
    'message_key_families = []\\n\\n'
    '[[extension_fillers]]\\n'
    'piece = "F4"\\n'
    'factory = "engine.app.fillers:build_f4_fillers"\\n'
    'interfaces = ["X14"]\\n'
    'store_modules = []\\n\\n'
    '[[non_session_actors]]\\n'
    'id = "app:oc-manager-app"\\n'
    'kind = "app"\\n'
    'unit = "oc-manager-app.service"\\n'
    'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\\n',
    encoding="utf-8",
)
identity.DEFAULT_OWNERSHIP_CONFIG = cfg
ns_link = tmp_dir / "ns_oc-manager-app"
ns_link.symlink_to("cgroup:[4026531835]")
cg = tmp_dir / "cg_oc-manager-app"
cg.write_text("0::/system.slice/oc-manager-app.service\\n", encoding="utf-8")
identity.DEFAULT_NS_LINK = ns_link
identity.DEFAULT_CGROUP_FILE = cg

proc = tmp_dir / "proc"
boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
boot_path.parent.mkdir(parents=True, exist_ok=True)
boot_path.write_text("boot-node-route\\n", encoding="utf-8")
state_process.PROC = proc
state_process.BOOT_ID_PATH = boot_path
room_mod._read_opencode_active = lambda: set()
room_mod._read_opencode_recent_messages = lambda _sid: []

def write_stat(pid, ticks):
    p = proc / str(pid) / "stat"
    p.parent.mkdir(parents=True, exist_ok=True)
    after = ["S"] + ["0"] * 18 + [str(ticks)] + ["0"] * 10
    p.write_text(f"{pid} (claude) " + " ".join(after) + "\\n", encoding="utf-8")

store = Store.open(create=True)
state_schema.ensure(store)
app_schema.ensure(store)
mark_schema.ensure(store)
purge_schema.ensure(store)
refusals_schema.ensure(store)

write_stat(6101, 1111)
write_stat(6102, 1112)
with store.write("state") as tx:
    # [ap:40QKKD] §§2.1-2.2: fixture rows hold live_state and activity, not retired close flags.
    tx.execute(
        "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
        "covered_seq, close_on_done, pid, pid_start, boot_id, started_at, live_state, last_activity_at) "
        "VALUES (?, 'claude', 'manager', 'role:primary', 444, 1, 1, 0, 0, 6101, 1111, 'boot-node-route', 1700000000.0, 'running', 1700000000.0)",
        (sys.argv[3],),
    )
    tx.execute(
        "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
        "pid, pid_start, boot_id, started_at, live_state, last_activity_at, stop_act_generation) "
        "VALUES (?, 'claude', 'manager', 1, 0, 0, 0, 6102, 1112, 'boot-node-route', 1700000000.0, 'stopped', 1700000100.0, 1)",
        (sys.argv[4],),
    )
    tx.execute(
        "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
        "started_at, label, live_state, last_activity_at) "
        "VALUES (?, 'opencode', 'manager_sub', 1, 0, 0, 0, 1700000050.0, 'OpenCode Sub 444-a', 'running', 1700000050.0)",
        (sys.argv[5],),
    )

# [ap:40QKKD] §§5.1, 6.2: only recorded purge state makes an exact Send fail as deleted.
with store.write("purge") as tx:
    tx.execute(
        "INSERT INTO purges (target, engine, state, members_json) VALUES (?, 'claude', 'purged', '[]')",
        (sys.argv[4],),
    )

team = "fixture-team.cloudflareaccess.com"
aud = "fixture-aud-0123456789abcdef"
email = "dan@example.test"
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
kid = "fixture-kid-1"
now = int(time.time())
token = jwt.encode(
    {"aud": [aud], "iss": "https://" + team, "email": email, "iat": now, "nbf": now,
     "exp": now + 600, "type": "app", "sub": "fixture-user"},
    key, algorithm="RS256", headers={"kid": kid},
)
jwks = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "alg": "RS256", "use": "sig"}]}
ver = AccessVerifier(team, aud, email, fetch=lambda _url: jwks)

httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
httpd.store = store
httpd.access_verifier = ver
thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
thread.start()

print(json.dumps({
    "ready": True,
    "baseUrl": f"http://127.0.0.1:{httpd.server_address[1]}",
    "jwt": token,
    "email": email,
    "serverFile": str(Path(server.__file__).resolve()),
    "vocabFile": str(Path(vocab.__file__).resolve()),
}), flush=True)

try:
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "messages":
            rows = [dict(r) for r in store.read("SELECT * FROM messages ORDER BY id")]
            print(json.dumps({"messages": rows}), flush=True)
        elif cmd == "quit":
            break
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)
    store.close()
`;

async function startRealServer() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'opc-reply-send-route-'));
  const env = { ...process.env, PYTHONDONTWRITEBYTECODE: '1' };
  delete env.PYTHONPATH;
  delete env.AGY_SCRIPTS;
  const child = spawn(pickPython(), ['-u', '-c', PY_SERVER_HARNESS, WT_PANE, tmpDir, SID_444, SID_DELETED, SID_OC_MGR], {
    env,
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let stderr = '';
  child.stderr.on('data', chunk => { stderr += chunk.toString('utf8'); });
  const rl = readline.createInterface({ input: child.stdout });
  const nextLine = () => new Promise((resolve, reject) => {
    const onLine = line => { cleanup(); resolve(JSON.parse(line)); };
    const onExit = code => { cleanup(); reject(new Error(`server exited ${code}: ${stderr}`)); };
    const cleanup = () => { rl.off('line', onLine); child.off('exit', onExit); };
    rl.once('line', onLine);
    child.once('exit', onExit);
  });
  const ready = await nextLine();
  assert.ok(ready.serverFile.startsWith(WT_ROOT), `server imported outside worktree: ${ready.serverFile}`);
  assert.ok(ready.vocabFile.startsWith(WT_ROOT), `vocab imported outside worktree: ${ready.vocabFile}`);
  return {
    ...ready,
    async messages() {
      child.stdin.write('messages\n');
      return (await nextLine()).messages;
    },
    async close() {
      try { child.stdin.write('quit\n'); child.stdin.end(); } catch (_) {}
      await new Promise(resolve => child.once('exit', resolve));
      rl.close();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    },
  };
}

const appSrc = readStatic('app.js');
const appReplyAdapterSlice = appSrc.slice(appSrc.indexOf('function replyTargetRef('), appSrc.indexOf('let desktopSendCompletion'));
const appHttpSlice = appSrc.slice(appSrc.indexOf('function apiErrorText('), appSrc.indexOf('async function refreshRoomState('));

const mSrc = readStatic('m.js');
const mMidSlice = mSrc.slice(mSrc.indexOf('  function mid('), mSrc.indexOf('  function noContext('));
const mApiSlice = mSrc.slice(mSrc.indexOf('  function apiErrorText('), mSrc.indexOf('  function selectedSendableManager('));
const mDeliverySlice = mSrc.slice(mSrc.indexOf('  function deliveryTargetOf('), mSrc.indexOf('  // The main box captures'));

function mountDesktopDelivery(f, srv, sendLog) {
  const baseFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === '/api/send') {
      const headers = { ...(init.headers || {}), 'Cf-Access-Jwt-Assertion': srv.jwt };
      const res = await globalThis.fetch(srv.baseUrl + u, { ...init, headers });
      const text = await res.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch (_) {}
      sendLog.push({ url: u, request: JSON.parse(String(init.body || '{}')), status: res.status, data });
      return { ok: res.ok, status: res.status, text: async () => text, json: async () => data };
    }
    return baseFetch(url, init);
  };
  f.ctx.refreshRoomState = async sid => { f.state.roomRefreshes = (f.state.roomRefreshes || []).concat([sid]); };
  vm.runInContext(appHttpSlice + '\n' + appReplyAdapterSlice, f.ctx);
}

function mountPhoneDelivery(f, srv, sendLog) {
  const baseFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u === '/api/send') {
      const headers = { ...(init.headers || {}), 'Cf-Access-Jwt-Assertion': srv.jwt };
      const res = await globalThis.fetch(srv.baseUrl + u, { ...init, headers });
      const text = await res.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch (_) {}
      sendLog.push({ url: u, request: JSON.parse(String(init.body || '{}')), status: res.status, data });
      return { ok: res.ok, status: res.status, text: async () => text, json: async () => data };
    }
    return baseFetch(url, init);
  };
  f.ctx.refreshRoomState = async sid => { f.state.roomRefreshes = (f.state.roomRefreshes || []).concat([sid]); };
  vm.runInContext(mMidSlice + '\n' + mApiSlice + '\n' + mDeliverySlice, f.ctx);
}

test('control: real desktop postSendBody -> apiJson -> real server.py commits role:primary through real Mail(store)', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const f = page();
    mountDesktopDelivery(f, srv, sendLog);
    const ans = await f.ctx.postSendBody({
      target: 'role:primary',
      messageUuid: 'ctrl-node-primary-1',
      original: 'Control standing-role words.',
      submitted: 'Control standing-role words.',
      reply_segments: null,
    });
    assert.equal(sendLog.length, 1);
    assert.equal(sendLog[0].status, 200);
    assert.equal(ans.created, true);
    const msgs = await srv.messages();
    assert.equal(msgs.length, 1);
    assert.equal(msgs[0].to, 'role:primary');
    assert.equal(msgs[0].delivery, 'steer');
    assert.equal(msgs[0].author_kind, 'dan_app');
    assert.equal(msgs[0].door, 'cloudflare_access:' + srv.email);
  } finally {
    await srv.close();
  }
});

test('desktop Reply exact reported sequence (record chunks -> Refine without sending -> 1 block -> Send 1) commits bare <sid> through real server.py + Room + Mail(store)', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const oneBlockPlan = JSON.stringify({
      blocks: [{
        id: 'b1', kind: 'related', heading: 'Reply route investigation',
        summary: 'The assistant asked for a check of the exact Reply Send route.',
        ranges: [[1, 1]], glue: [],
      }],
      omit: [],
      feedback: null,
    });
    const transcription = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || text;
    const f = page({ planText: oneBlockPlan, refineText: transcription });
    mountDesktopDelivery(f, srv, sendLog);

    const key = 'item:claude:' + SID_444 + '@turn-444';
    f.ctx.opcReply.configure({
      host: {
        target: () => ({ session: 'claude:' + SID_444, name: 'Manager-Session-444' }),
        origin: () => ({
          backend: 'claude',
          target: { id: SID_444, targetRef: SID_444, executionId: SID_444, role: 'Manager', source: 'room' },
        }),
        deliver: context => f.ctx.deliverCoreReply(context),
        focus() {},
      },
    });

    // 1. Open Reply on a Manager-Session-444 turn.
    assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Earlier Manager-Session-444 reply.' }), true);
    const c = f.ctx.opcComposer.get();

    // 2. Record ElevenLabs chunk (inert fixture; zero live provider calls) and pause/finish without sending.
    f.replyDictation('Please check the exact Reply Send route for Manager-Session-444.');
    c.record(); await c.settled();
    f.talk(); c.pause(); await c.settled();
    c.finish({ send: false }); await c.settled();

    // 3. One-pass autoPlan: background structure -> block plan (1 related block produced, chosen automatically).
    const r = f.ctx.opcReply.reply(key);
    const pill = c.state().pills[c.state().shown[r.box]];
    assert.ok(pill, 'the speaking-box pill stays open after Finish without send');
    assert.equal(pill.meta.plan.blocks.length, 1, 'expected exactly 1 planned Reply block');
    assert.equal(pill.meta.plan.blocks[0].kind, 'related');
    assert.equal(pill.meta.plan.blocks[0].danText, 'Please check the exact Reply Send route for Manager-Session-444.');
    const blockId = pill.id;
    assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');

    // 4. Press Send (1): modal disappears immediately and real deliverCoreReply -> postSendBody -> apiJson hits real server.py.
    f.q('.opc-note-save').click();
    assert.equal(f.q('.opc-reply'), null, 'Reply modal closes immediately on Send (1)');
    await c.settled();

    assert.equal(sendLog.length, 1, 'expected exactly one real HTTP POST /api/send');
    assert.equal(sendLog[0].request.target, 'session:' + SID_444);
    assert.ok(typeof sendLog[0].request.messageUuid === 'string' && sendLog[0].request.messageUuid.length > 0);
    assert.ok(Array.isArray(sendLog[0].request.reply_segments) && sendLog[0].request.reply_segments.length >= 2);

    // Inspect failure surface if server rejected (pre-fix 493642582 gives HTTP 503 InvalidRecipient + '!' pill).
    const pillAfter = c.state().pills[blockId];
    if (sendLog[0].status !== 200) {
      assert.fail(
        `Real server.py rejected exact Reply Send: HTTP ${sendLog[0].status} ${JSON.stringify(sendLog[0].data)}; ` +
        `pill phase=${pillAfter?.phase} note=${JSON.stringify(pillAfter?.note)}`
      );
    }

    assert.equal(sendLog[0].status, 200);
    assert.equal(pillAfter, undefined, 'acknowledged Reply pill must be removed');
    assert.equal(f.ctx.opcReply.waiting(key), false);
    assert.deepEqual(f.state.roomRefreshes, [SID_444]);

    const msgs = await srv.messages();
    assert.equal(msgs.length, 1);
    assert.equal(msgs[0].to, SID_444, 'Mail must record canonical bare session id without session: prefix');
    assert.equal(msgs[0].key, sendLog[0].request.messageUuid);
    assert.equal(msgs[0].delivery, 'steer');
    assert.equal(msgs[0].author_kind, 'dan_app');
    assert.equal(msgs[0].door, 'cloudflare_access:' + srv.email);
    assert.ok(msgs[0].body.includes('Please check the exact Reply Send route for Manager-Session-444.'));
    assert.ok(msgs[0].reply_segments_json && JSON.parse(msgs[0].reply_segments_json).some(s => s.kind === 'dan'));
  } finally {
    await srv.close();
  }
});

test('phone /m Reply route via real m.js::phoneSendDelivery -> sendBodyFor -> apiJson commits bare <sid> through real server.py', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const oneBlockPlan = JSON.stringify({
      blocks: [{
        id: 'b1', kind: 'related', heading: 'Phone reply check', summary: 'Summary of the turn.',
        ranges: [[1, 1]], glue: [],
      }],
      omit: [],
      feedback: null,
    });
    const f = page({ planText: oneBlockPlan });
    mountPhoneDelivery(f, srv, sendLog);

    const key = 'item:claude:' + SID_444 + '@turn-phone-444';
    f.ctx.opcReply.configure({
      sheet: true,
      host: {
        target: () => ({ session: SID_444, name: 'Manager-Session-444' }),
        origin: () => ({ id: SID_444, title: 'Manager-Session-444', turnLive: false }),
        deliver: context => f.ctx.phoneSendDelivery(context),
        focus() {},
      },
    });

    assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Phone turn.' }), true);
    const c = f.ctx.opcComposer.get();
    const box = f.q('textarea');
    box.value = 'Phone reply words for Manager-Session-444.';
    box.fire('input');
    await f.advance(1600); await c.settled();
    assert.equal(f.state.plans.length, 1, 'expected one one-pass Reply plan');
    assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
    f.q('.opc-note-save').click();
    await c.settled();

    assert.equal(sendLog.length, 1);
    assert.equal(sendLog[0].request.target, 'session:' + SID_444);
    assert.equal(sendLog[0].status, 200, `Phone Reply rejected: HTTP ${sendLog[0].status} ${JSON.stringify(sendLog[0].data)}`);
    assert.equal(f.ctx.opcReply.waiting(key), false);

    const msgs = await srv.messages();
    assert.equal(msgs.length, 1);
    assert.equal(msgs[0].to, SID_444);
    assert.equal(msgs[0].delivery, 'steer', 'phone Reply defaults to steer even when turnLive=false (sendDeliveryFor deleted)');
    assert.equal(msgs[0].author_kind, 'dan_app');
    assert.equal(msgs[0].original_text, sendLog[0].request.original);
    assert.ok(msgs[0].reply_segments_json, 'phone Reply must persist structured reply_segments_json');
    const phoneSegs = JSON.parse(msgs[0].reply_segments_json);
    const quoteSegs = phoneSegs.filter(s => s.kind === 'quote');
    const danSegs = phoneSegs.filter(s => s.kind === 'dan');
    assert.ok(quoteSegs.length >= 1 && quoteSegs.some(s => s.text.includes('Summary of the turn.')));
    assert.deepEqual(danSegs.map(s => s.text), ['Phone reply words for Manager-Session-444.']);
    assert.ok(!danSegs.some(s => /REPLY TO AN EARLIER MESSAGE|Summary of what I am replying to/i.test(s.text)));
  } finally {
    await srv.close();
  }
});

test('desktop OpenCode live Room Reply (opencode-manager.js::validate -> roomOpenCodeTargetFromSession -> deliverCoreReply -> real server.py) commits bare <sid>', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const oneBlockPlan = JSON.stringify({
      blocks: [{
        id: 'b1', kind: 'related', heading: 'OpenCode Reply check', summary: 'Summary.',
        ranges: [[1, 1]], glue: [],
      }],
      omit: [],
      feedback: null,
    });
    const f = page({ planText: oneBlockPlan });
    const baseFetch = f.ctx.fetch;
    f.ctx.fetch = async (url, init = {}) => {
      const u = String(url);
      if (u === '/api/send' || u.startsWith('/api/v2/sessions/')) {
        const headers = { ...(init.headers || {}), 'Cf-Access-Jwt-Assertion': srv.jwt };
        const res = await globalThis.fetch(srv.baseUrl + u, { ...init, headers });
        const text = await res.text();
        let data = null;
        try { data = text ? JSON.parse(text) : null; } catch (_) {}
        if (u === '/api/send') sendLog.push({ url: u, request: JSON.parse(String(init.body || '{}')), status: res.status, data });
        return { ok: res.ok, status: res.status, text: async () => text, json: async () => data };
      }
      return baseFetch(url, init);
    };
    f.ctx.refreshRoomState = async sid => { f.state.roomRefreshes = (f.state.roomRefreshes || []).concat([sid]); };
    const ocMgrSrc = readStatic('opencode-manager.js');
    const engineOfSlice = appSrc.slice(appSrc.indexOf('function engineOf('), appSrc.indexOf('function hostExecutionMatches('));
    const ocNormSlice = appSrc.slice(appSrc.indexOf('function roomOpenCodeTargetFromSession('), appSrc.indexOf('function validatedClaudeTarget('));
    vm.runInContext(ocMgrSrc + '\n' + engineOfSlice + '\n' + ocNormSlice + '\n' + appHttpSlice + '\n' + appReplyAdapterSlice, f.ctx);

    const validatedData = await f.ctx.opcOpenCodeManager.validate(SID_OC_MGR, undefined, f.ctx.fetch);
    const ocTarget = f.ctx.roomOpenCodeTargetFromSession(validatedData, SID_OC_MGR);
    assert.equal(ocTarget.sessionId, SID_OC_MGR);
    assert.equal(ocTarget.isPrimary, false);
    assert.equal(ocTarget.holdsSeat, false);

    const key = 'item:opencode:' + SID_OC_MGR + '@turn-oc-1';
    f.ctx.opcReply.configure({
      host: {
        target: () => ({ session: 'opencode:' + SID_OC_MGR, name: ocTarget.title }),
        origin: () => ({ backend: 'claude', target: ocTarget, sendTarget: 'session:' + SID_OC_MGR }),
        deliver: context => f.ctx.deliverCoreReply(context),
        focus() {},
      },
    });

    assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'OpenCode turn.' }), true);
    const c = f.ctx.opcComposer.get();
    const box = f.q('textarea');
    box.value = 'Reply directly to OpenCode sub-session.';
    box.fire('input');
    await f.advance(1600); await c.settled();
    assert.equal(f.state.plans.length, 1, 'expected one one-pass Reply plan');
    assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
    f.q('.opc-note-save').click();
    await c.settled();

    assert.equal(sendLog.length, 1);
    assert.equal(sendLog[0].status, 200);
    assert.equal(sendLog[0].request.target, 'session:' + SID_OC_MGR);
    const msgs = await srv.messages();
    assert.equal(msgs.length, 1);
    assert.equal(msgs[0].to, SID_OC_MGR);
    assert.equal(msgs[0].delivery, 'steer');
    assert.equal(msgs[0].author_kind, 'dan_app');
  } finally {
    await srv.close();
  }
});

test('phone delivery uses the same default for every target and preserves explicit queue', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const f = page();
    mountPhoneDelivery(f, srv, sendLog);
    const expected = [];
    for (const target of ['role:primary', 'role:inbox', 'role:desk', 'session:' + SID_444]) {
      for (const turnLive of [false, null, true]) {
        for (const delivery of [undefined, 'queue']) {
          const number = expected.length + 1;
          await f.ctx.phoneSendDelivery({
            to: { target, manager: { id: SID_444, turnLive } },
            text: `Phone delivery case ${number}.`,
            sendId: `phone-delivery-${number}`,
            ...(delivery ? { delivery } : {}),
          });
          expected.push(delivery || 'steer');
          assert.equal(sendLog.at(-1).status, 200);
          assert.equal(sendLog.at(-1).request.delivery, delivery || 'steer');
        }
      }
    }
    const rows = await srv.messages();
    assert.equal(rows.length, expected.length);
    assert.deepEqual(rows.map(row => row.delivery), expected);
  } finally {
    await srv.close();
  }
});

test('desktop Reply to deleted exact session refuses HTTP 409 target_deleted, keeps words/id and shows ! on reopen', async () => {
  const srv = await startRealServer();
  try {
    const sendLog = [];
    const oneBlockPlan = JSON.stringify({
      blocks: [{
        id: 'b1', kind: 'related', heading: 'Deleted session check', summary: 'Summary.',
        ranges: [[1, 1]], glue: [],
      }],
      omit: [],
      feedback: null,
    });
    const f = page({ planText: oneBlockPlan });
    mountDesktopDelivery(f, srv, sendLog);

    const key = 'item:claude:' + SID_DELETED + '@turn-closed';
    f.ctx.opcReply.configure({
      host: {
        target: () => ({ session: 'claude:' + SID_DELETED, name: 'Deleted Manager' }),
        origin: () => ({
          backend: 'claude',
          target: { id: SID_DELETED, targetRef: SID_DELETED, executionId: SID_DELETED, role: 'Manager', source: 'room' },
        }),
        deliver: context => f.ctx.deliverCoreReply(context),
        focus() {},
      },
    });

    assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Deleted turn.' }), true);
    const c = f.ctx.opcComposer.get();
    const box = f.q('textarea');
    box.value = 'Keep these words when session is deleted.';
    box.fire('input');
    await f.advance(1600); await c.settled();
    assert.equal(f.state.plans.length, 1, 'expected one one-pass Reply plan');
    const shown = c.state().shown['reply:' + key];
    const planned = c.state().pills[shown];
    assert.equal(planned.meta.plan.blocks.length, 1);
    const blockId = planned.id;

    f.q('.opc-note-save').click();
    await c.settled();

    assert.equal(sendLog.length, 1);
    // [ap:40QKKD] §§5.1, 6.2: deletion is the 409 refusal; stopped sessions instead resume.
    assert.equal(sendLog[0].status, 409, `Expected 409 target_deleted, got ${sendLog[0].status} ${JSON.stringify(sendLog[0].data)}`);
    assert.equal(sendLog[0].data.status, 'target_deleted');

    const failed = c.state().pills[blockId];
    assert.ok(failed && failed.phase === 'failed');
    assert.ok(failed.sendId);
    assert.ok(failed.text.includes('Keep these words when session is deleted.'));

    // Reopening Reply still preserves the failed pill and names the unavailable session.
    assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Deleted turn.' }), true);
    assert.equal(f.q('.opc-plan-pills').children.length, 1, 'the failed plan pill survives reopen');
    assert.equal(f.q('.opc-plan-pill-label').textContent, 'Deleted session check');
    assert.match(f.q('.opc-structure-text').textContent, /! Not sent:/);
    assert.match(f.q('.opc-structure-text').textContent, new RegExp(SID_DELETED));
    // [ap:40QKKD] §5.1: the deleted-target App refusal precedes Mail insertion.
    assert.deepEqual(await srv.messages(), [], '409 target_deleted must write zero Mail rows');
  } finally {
    await srv.close();
  }
});
