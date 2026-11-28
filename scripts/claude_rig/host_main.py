"""The rig's scratch host: today's ``Host`` on its own state root and socket, launching stand-in agents.

Run only by ``scripts/claude_rig/run.py`` (never by hand, never on the live root or socket). Before the host exists it
cuts every path to anything live exactly as ``scripts/conftest.py`` does for the suite: its own socket for every
``oc_*`` lookup, private doorbell, History, inbox, allocator, meter-wake and archive state, no Workflowy daemon, no
OpenCode prompt, no live Conductor resolution, no account selection. The host is otherwise unchanged: the stand-ins
reach it through its ordinary launch path on the channels transport (FIFO stdin, appended stdout/stderr files), as
production processes do. SIGTERM is the host's own drain-and-exit, so a second start on the same root measures
adoption.
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
LIVE_ROOT = Path.home() / '.local/state/opencode-companion/claude-headless'


def isolate(scratch, socket_path):
    """Everything live cut off before any host or oc_* module runs (mirrors scripts/conftest.py)."""
    os.environ.update({'OC_CLAUDE_HOST_SOCKET': str(socket_path), 'OC_DOORBELL_DIR': str(scratch / 'doorbells'),
                       'OC_STREAM_NATIVE_ROOT': str(scratch / 'stream-native'), 'OC_SEAT_POSTURE': 'off',
                       'OC_ARCHIVE_LEDGER': str(scratch / 'archive' / 'cuts.jsonl'),
                       'OPENCODE_BASE': 'http://127.0.0.1:9'})
    history = scratch / 'history-settings.json'
    history.write_text(json.dumps({key: str(scratch / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'), ('archive_path', 'history/archive.sqlite3'),
        ('export_dir', 'exports'))}), encoding='utf-8')
    os.environ['OC_SESSION_HISTORY_CONFIG'] = str(history)
    for name in ('CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'OPENCODE_SESSION_ID', 'CLAUDE_PID',
                 'OC_CLAUDE_BACKEND', 'WORKFLOWY_MCP_URL'):
        os.environ.pop(name, None)
    sys.path.insert(0, str(SCRIPTS))
    import oc_allocator_agent
    import oc_backend
    import oc_client
    import oc_common
    import oc_inbox_agent
    import oc_usage_wake
    import oc_view
    from claude_headless import observer_recovery

    def no_daemon():
        raise RuntimeError('the rig never reaches the live Workflowy daemon')

    def no_prompt(*args, **kwargs):
        raise RuntimeError('the rig never prompts OpenCode')

    async def no_conductor(program):
        raise RuntimeError('the rig never resolves a live Conductor')
    oc_common._mcp_url = oc_view._mcp_url = no_daemon
    oc_client.oc_prompt = no_prompt
    observer_recovery.resolve_current_conductor = no_conductor
    oc_allocator_agent.STATE_DIR = scratch / 'allocator-agent'
    oc_inbox_agent.STATE_DIR = scratch / 'inbox-agent'
    oc_usage_wake.WAKE_DIR = scratch / 'meter-wake'
    oc_usage_wake._SPAWN = lambda *args, **kwargs: None
    oc_backend.selected_account = lambda: dict(oc_backend.DEFAULT_ACCOUNT)
    oc_backend._quota_usage = lambda account, now: {'ok': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-root', required=True)
    parser.add_argument('--socket-path', required=True)
    parser.add_argument('--reports', required=True)
    parser.add_argument('--frame-rate', default='15')
    parser.add_argument('--hook-every', default='5')
    parser.add_argument('--permission-every', default='10')
    args = parser.parse_args(argv)
    root, socket_path = Path(args.state_root).resolve(), Path(args.socket_path)
    if root == LIVE_ROOT.resolve() or LIVE_ROOT.resolve() in root.parents or socket_path.name == 'host.sock' and \
            socket_path.parent.name.startswith('cc-'):
        raise SystemExit('refused: the rig runs on a scratch root and socket, never the live host')
    isolate(root.parent, socket_path)
    from claude_headless.host import Host
    from claude_headless.store import private_file

    async def auth():
        return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}

    agent_env = {key: value for key, value in os.environ.items() if key in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'HOME')}
    agent_env.update(RIG_REPORT_DIR=args.reports, RIG_FRAME_RATE=args.frame_rate, RIG_HOOK_EVERY=args.hook_every,
                     RIG_PERMISSION_EVERY=args.permission_every)

    def builder(run_dir, **kwargs):
        for name in ('settings.json', 'mcp.json', 'prompt.md'):
            private_file(run_dir / name, b'rig')
        return {'argv': [sys.executable, '-I', '-S', str(HERE / 'agent.py'), '--run-dir', str(run_dir)],
                'env': dict(agent_env), 'safe': {'rig': True}}

    # TODO(line B, [ap:BQKQDF] item 36): once line B's Reader fork-parent function is on host-architecture, call it
    # here, before the Host is constructed, exactly as scripts/claude_host.py does (one line).
    started = time.monotonic()
    host = Host(root, socket_path, launch_builder=builder, auth_check=auth,
                stdio_proof={'ok': True, 'reason': 'rig stand-in agents'})
    print(json.dumps({'rig_host': 'constructed', 'pid': os.getpid(), 'seconds': round(time.monotonic() - started, 3),
                      'startup': host.startup}), flush=True)
    asyncio.run(host.serve())


if __name__ == '__main__':
    main()
