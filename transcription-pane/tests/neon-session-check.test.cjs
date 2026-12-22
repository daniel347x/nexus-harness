// End-to-end failing-first proofs for Manager App #neon-open-check ([ap:Q4VUDJ] rev 3, [ap:EFIW4A]):
// drives the worktree's real transcription-pane/static/app.js #neon-open-check handler against
// the worktree's real transcription-pane/server.py Handler over loopback HTTP, backed by a private
// tmp engine.sqlite3, real Room.running_sessions, and real server.antigravity_processes(proc=fake_proc).
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { pane } = require('./pane-fixture.cjs');

const WT_PANE = path.resolve(__dirname, '..');
const WT_ROOT = path.resolve(WT_PANE, '..');

function pickPython() {
  if (process.env.OC_PY && fs.existsSync(process.env.OC_PY)) return process.env.OC_PY;
  const venvPy = path.join(os.homedir(), '.local/share/opencode-companion/test-venv/bin/python');
  if (fs.existsSync(venvPy)) return venvPy;
  return 'python3';
}

const PY_HARNESS = `
import json, os, shutil, sys, threading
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

from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.state import process as state_process, schema as state_schema
from engine.store import Store, default_path
import server

with Store.open(default_path(), create=True) as store:
    state_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)

fake_proc = tmp_dir / "proc"
fake_proc.mkdir(parents=True, exist_ok=True)
live_witness = state_process.capture_witness(os.getpid())
assert live_witness is not None, "current test harness process must have a live OS witness"

def reset_proc(entries):
    if fake_proc.exists():
        for root_dir, dirs, files in os.walk(fake_proc):
            for d in dirs:
                try: os.chmod(os.path.join(root_dir, d), 0o700)
                except OSError: pass
            for f in files:
                fp = os.path.join(root_dir, f)
                if not os.path.islink(fp):
                    try: os.chmod(fp, 0o600)
                    except OSError: pass
        shutil.rmtree(fake_proc)
    fake_proc.mkdir(parents=True, exist_ok=True)
    for item in entries:
        pid = int(item["pid"])
        pdir = fake_proc / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        exe = item["exe"]
        os.symlink(exe, pdir / "exe")
        argv = item.get("argv", [exe])
        cmd_path = pdir / "cmdline"
        cmd_path.write_bytes(b"\\0".join(part.encode("utf-8") for part in argv) + (b"\\0" if argv else b""))
        (pdir / "statm").write_text("100 50 0 0 0 0 0\\n", encoding="utf-8")
        comm = item.get("comm") or os.path.basename(exe)
        (pdir / "comm").write_text(comm + "\\n", encoding="utf-8")
        (pdir / "stat").write_text(
            f"{pid} ({comm}) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 12345 0 0\\n",
            encoding="utf-8",
        )
        if item.get("unreadable_cmdline"):
            os.chmod(cmd_path, 0o000)

def reset_sessions(rows):
    with Store.open(default_path(), create=True) as store:
        with store.write("state") as tx:
            tx.execute("DELETE FROM sessions")
            for row in rows:
                state = row.get("process_kind", "not_known")
                if state == "alive":
                    pid, pid_start, boot_id = live_witness["pid"], live_witness["pid_start"], live_witness["boot_id"]
                elif state == "gone":
                    pid, pid_start, boot_id = 424242, 99, "old-boot"
                else:
                    pid, pid_start, boot_id = None, None, None
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, row, program, seat, label, holds_seat, "
                    "covered_seq, close_on_done, pid, pid_start, boot_id, live_state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?, ?, ?)",
                    (
                        row["id"], row["engine"], row.get("role", "worker"), row.get("row"),
                        row.get("program"), row.get("seat"), row.get("label"),
                        pid, pid_start, boot_id, row.get("live_state", "running"),
                    ),
                )

httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
httpd.daemon_threads = True
httpd.antigravity_processes = lambda: server.antigravity_processes(proc=fake_proc)
thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
thread.start()
sys.stdout.write(json.dumps({"ready": True, "url": f"http://127.0.0.1:{httpd.server_port}"}) + "\\n")
sys.stdout.flush()

try:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        cmd = json.loads(line)
        if cmd["op"] == "setup":
            reset_sessions(cmd.get("sessions", []))
            reset_proc(cmd.get("procs", []))
            sys.stdout.write(json.dumps({"ok": True}) + "\\n")
            sys.stdout.flush()
        elif cmd["op"] == "quit":
            break
finally:
    reset_proc([])
    httpd.shutdown()
    thread.join(5)
    httpd.server_close()
`;

function startRealServer(tmpDir) {
  return new Promise((resolve, reject) => {
    const child = spawn(pickPython(), ['-u', '-c', PY_HARNESS, WT_PANE, tmpDir], {
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let stderr = '';
    child.stderr.on('data', chunk => { stderr += chunk.toString(); });
    const rl = readline.createInterface({ input: child.stdout });
    const waiters = [];
    rl.on('line', line => {
      const next = waiters.shift();
      if (next) next.resolve(JSON.parse(line));
    });
    child.on('exit', code => {
      while (waiters.length) {
        waiters.shift().reject(new Error(`harness exited (${code}): ${stderr}`));
      }
    });
    const nextLine = () => new Promise((res, rej) => waiters.push({ resolve: res, reject: rej }));
    nextLine().then(msg => {
      resolve({
        url: msg.url,
        setup: async (sessions, procs) => {
          child.stdin.write(JSON.stringify({ op: 'setup', sessions, procs }) + '\n');
          const ack = await nextLine();
          assert.equal(ack.ok, true);
        },
        stop: async () => {
          try { child.stdin.write(JSON.stringify({ op: 'quit' }) + '\n'); } catch (_) {}
          child.stdin.end();
          await new Promise(res => child.once('exit', res));
        },
      });
    }, reject);
  });
}

function mountRealPage(baseUrl) {
  const realFetch = globalThis.fetch.bind(globalThis);
  const p = pane({
    coreHook(ctx) {
      const origGet = ctx.document.getElementById;
      ctx.document.getElementById = id => {
        const node = origGet(id);
        if (node && !node.append) {
          node.children = node.children || [];
          node.append = (...items) => { node.children = (node.children || []).concat(items); };
        }
        return node;
      };
      ctx.document.createElement = tag => ({
        tagName: String(tag).toUpperCase(),
        textContent: '',
        children: [],
        append(...items) { this.children.push(...items); },
      });
      ctx.fetch = (url, opts) => {
        if (url === '/api/neon/sessions' || url === '/api/claude/open-sessions' || url === '/api/sessions/stopped') {
          return realFetch(new URL(url, baseUrl), opts);
        }
        if (typeof url === 'string' && url.startsWith('/api/usage')) {
          return Promise.resolve({ ok: false, status: 503, json: async () => ({ ok: false }) });
        }
        throw new Error('Unexpected fetch in neon-session-check test: ' + url);
      };
    },
  });
  p.api.wire();
  return p;
}

const listTexts = el => (el.children || []).map(node => node.textContent);

test('Manager App #neon-open-check end-to-end against real server routes', async t => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'oc-neon-check-'));
  const srv = await startRealServer(tmpDir);
  t.after(async () => {
    await srv.stop();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  await t.test('Defect 1: real /proc agy binary makes sign-in not safe and ignores python3 agy_context_mcp.py', async () => {
    await srv.setup([], [
      { pid: 51001, exe: '/home/daniel347x/.local/bin/agy', argv: ['/home/daniel347x/.local/bin/agy', 'acp', '--worker'], comm: 'agy' },
      { pid: 51002, exe: '/usr/bin/python3', argv: ['/usr/bin/python3', '-B', '/repo/scripts/agy_context_mcp.py'], comm: 'python3' },
    ]);
    const raw = await (await fetch(srv.url + '/api/neon/sessions')).json();
    assert.equal(raw.safeToSignIn, false);
    assert.deepEqual(raw.processes, [{ pid: 51001, executable: '/home/daniel347x/.local/bin/agy' }]);
    assert.equal(raw.ok, true);
    assert.equal(raw.count, 0);

    const p = mountRealPage(srv.url);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, '0 Neon sessions open: not safe to sign in');
    assert.match(p.el('neon-session-checked').textContent, /1 native agy process\b/);
    assert.deepEqual(listTexts(p.el('neon-session-list')), [
      'Native agy process · PID 51001 · /home/daniel347x/.local/bin/agy',
    ]);
  });

  await t.test('Defect 2: Neon Room rows with NULL label, fail-closed not known, safe when clear, and 503 on unreadable cmdline', async () => {
    const p = mountRealPage(srv.url);

    // (a) Alive + not known Neon rows with NULL labels, plus one live agy process.
    await srv.setup([
      { id: 'agy-11111111-1111-4111-8111-111111111111', engine: 'antigravity', role: 'worker', row: 'IMPL.primary', program: '[ap:X36V6H]', label: null, process_kind: 'alive' },
      { id: 'agy-22222222-2222-4222-8222-222222222222', engine: 'antigravity', role: 'standing', seat: 'role:desk', label: null, process_kind: 'not_known' },
    ], [
      { pid: 51011, exe: '/home/daniel347x/.local/bin/agy', argv: ['/home/daniel347x/.local/bin/agy', 'acp', '--process-per-session'], comm: 'agy' },
    ]);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, '2 Neon sessions open: not safe to sign in');
    assert.match(p.el('neon-session-checked').textContent, /1 native agy process\b/);
    assert.match(p.el('neon-session-checked').textContent, /1 process not known/);
    const rowsA = listTexts(p.el('neon-session-list'));
    assert.equal(rowsA.length, 3);
    assert.ok(rowsA.some(line => line.includes('[ap:X36V6H]') && line.includes('agy-11111111-1111-4111-8111-111111111111') && line.includes('process alive')));
    assert.ok(rowsA.some(line => line.includes('role:desk') && line.includes('agy-22222222-2222-4222-8222-222222222222') && line.includes('process not known')));
    assert.ok(rowsA.includes('Native agy process · PID 51011 · /home/daniel347x/.local/bin/agy'));

    // (b) 0 agy processes + one not known Room row => still NOT safe.
    await srv.setup([
      { id: 'agy-22222222-2222-4222-8222-222222222222', engine: 'antigravity', role: 'worker', label: null, process_kind: 'not_known' },
    ], []);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, '1 Neon sessions open: not safe to sign in');

    // (c) 0 agy processes + gone Room row (and empty Room) => safe to sign in.
    await srv.setup([
      { id: 'agy-33333333-3333-4333-8333-333333333333', engine: 'antigravity', role: 'worker', label: null, process_kind: 'gone' },
    ], []);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, '1 Neon sessions open: safe to sign in');

    await srv.setup([], []);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, '0 Neon sessions open: safe to sign in');

    // (d) Unreadable /proc/<pid>/cmdline (PermissionError -> sample.argv is None) => 503 and unavailable, never safe.
    await srv.setup([], [
      { pid: 51013, exe: '/home/daniel347x/.local/bin/agy', argv: ['/home/daniel347x/.local/bin/agy'], comm: 'agy', unreadable_cmdline: true },
    ]);
    const deniedResp = await fetch(srv.url + '/api/neon/sessions');
    assert.equal(deniedResp.status, 503);
    const deniedBody = await deniedResp.json();
    assert.equal(deniedBody.ok, false);
    assert.equal(deniedBody.status, 'process_read_failed');
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('neon-session-summary').textContent, 'Neon session count unavailable');
    assert.ok(!p.el('neon-session-summary').textContent.includes('safe'));
    assert.equal(listTexts(p.el('neon-session-list')).length, 0);
  });

  await t.test('Defect 3: Claude Room rows with NULL label render count and session list cleanly', async () => {
    await srv.setup([
      { id: 'cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', engine: 'claude', role: 'manager', seat: 'role:primary', label: null, process_kind: 'alive' },
      { id: 'cc-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', engine: 'claude', role: 'worker', row: 'ANALYST.veto', program: '[ap:X36V6H]', label: null, process_kind: 'not_known' },
    ], []);
    const p = mountRealPage(srv.url);
    await p.el('neon-open-check').onclick();
    assert.equal(p.el('claude-session-summary').textContent, '2 Claude sessions open');
    const claudeRows = listTexts(p.el('claude-session-list'));
    assert.equal(claudeRows.length, 2);
    assert.ok(claudeRows.some(line => line.includes('role:primary') && line.includes('cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa') && line.includes('process alive')));
    assert.ok(claudeRows.some(line => line.includes('[ap:X36V6H]') && line.includes('cc-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb') && line.includes('process not known')));

    const raw = await (await fetch(srv.url + '/api/claude/open-sessions')).json();
    assert.equal(raw.ok, true);
    assert.equal(raw.count, 2);
  });
});
