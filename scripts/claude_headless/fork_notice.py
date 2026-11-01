"""A truthful fork start: Claude Code's resume scan reports every background launch with no completion record as
"stopped", without checking that its process is alive. A fork's copy of a live conversation is full of such launches,
so the fork is told the source's running tasks died. CLAUDE_CODE_RESUME_SOURCE_ALIVE, Claude Code's own setting for a
fork it keeps the parent of, limits that scan to rows after a boundary; it filters the scanner's input, not what the
model is sent, so the prompt cache is untouched.

The setting is undocumented, so nothing here trusts a version. Before a fork uses it, `probe` runs the installed binary
once on a synthetic conversation, sealed off: a scratch home, no login, no user message, so no model call is possible.
It must report the launch after the boundary and not the one before. Both directions matter: a binary that ignored the
setting would keep today's notice, and one that stopped understanding the value would hide a fork's own lost task on a
resume (a non-ISO boundary makes the scan return without reporting anything). A failed or uncertain probe means the
setting is not used: today's notice plus the first message's sentence, and one warning line. A fork is never refused.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

SOURCE_ALIVE_ENV = 'CLAUDE_CODE_RESUME_SOURCE_ALIVE'
PROBE_BUDGET_SECONDS = 60
"""Bounds this side check only (it takes about 0.3 s): running out means today's behaviour, never a refusal."""
_INHERITED_TASK, _OWN_TASK = 'binherited', 'bownlost'
_PROBE_BOUNDARY = '2026-01-01T00:00:02.000Z'


def boundary_now() -> str:
    """The fork's frozen boundary, in the transcript's own timestamp form. Taken once, before the fork's process exists,
    so all of the fork's own rows fall after it; a resume reuses it, because a new one would hide the fork's own losses."""
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def source_alive_value(native_uuid: str, boundary: str) -> str:
    """Never the tempting `1`, and never a bare boundary: naming the fork's id limits the value to that one session."""
    return f'{native_uuid}|{boundary}'


def binary_identity(cli: str):
    """What one proof speaks for: the launcher's target and its size and time, so an update is proved again."""
    try:
        real = os.path.realpath(cli)
        stat = os.stat(real)
    except OSError:
        return None
    return [real, stat.st_size, stat.st_mtime_ns]


def _conversation(cwd: str, session: str) -> str:
    """A two-launch transcript: a background shell either side of the boundary, neither with a completion record."""
    lines, parent = [], None

    def add(kind: str, timestamp: str, message: dict, **extra):
        nonlocal parent
        row = str(uuid.uuid4())
        lines.append(json.dumps({'parentUuid': parent, 'isSidechain': False, 'type': kind, 'uuid': row, 'cwd': cwd,
                                 'sessionId': session, 'timestamp': timestamp, 'message': message, **extra}))
        parent = row

    def assistant(timestamp: str, content: list, stop: str):
        add('assistant', timestamp, {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant',
                                     'model': 'probe', 'stop_reason': stop, 'stop_sequence': None, 'content': content,
                                     'usage': {'input_tokens': 1, 'output_tokens': 1}})

    def launch(task: str, timestamp: str):
        call = 'toolu_' + uuid.uuid4().hex
        assistant(timestamp, [{'type': 'tool_use', 'id': call, 'name': 'Bash',
                               'input': {'command': 'sleep 1', 'run_in_background': True}}], 'tool_use')
        add('user', timestamp, {'role': 'user', 'content': [{'tool_use_id': call, 'type': 'tool_result', 'is_error': False,
                                                             'content': f'Command running in background with ID: {task}.'}]},
            toolUseResult={'stdout': '', 'stderr': '', 'interrupted': False, 'backgroundTaskId': task})

    add('user', '2026-01-01T00:00:00.000Z', {'role': 'user', 'content': 'probe'})
    launch(_INHERITED_TASK, '2026-01-01T00:00:01.000Z')
    launch(_OWN_TASK, '2026-01-01T00:00:03.000Z')
    assistant('2026-01-01T00:00:04.000Z', [{'type': 'text', 'text': 'ok'}], 'end_turn')
    return ''.join(line + '\n' for line in lines)


def judge(stdout: str) -> dict:
    """The probe's verdict from the native stream: which of the two launches did the binary report?"""
    reported = set()
    for line in stdout.splitlines():
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        if isinstance(frame, dict) and frame.get('type') == 'system' and frame.get('subtype') == 'task_notification':
            reported.add(frame.get('task_id'))
    if _INHERITED_TASK in reported:
        return {'ok': False, 'reason': 'it still reports tasks from before the boundary'}
    if _OWN_TASK not in reported:
        return {'ok': False, 'reason': "it did not report a fork's own lost task"}
    return {'ok': True, 'reason': None}


# @beacon[
#   id=claude-headless@fork_notice.probe,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Proves on the installed binary, never by its version, that the fork boundary hides inherited launches and still reports a fork's own: one sealed run (scratch home, no login, no user message, so no model call; about 0.3 s), once per binary. Any doubt is ok False with a reason and never raises: the fork then keeps today's notice and warns.,
# ]
async def probe(cli: str, budget: float = PROBE_BUDGET_SECONDS) -> dict:
    """{'ok', 'reason'}: may a fork launched by this binary use the setting? Never raises, never touches a real login."""
    home = process = None
    try:
        home = Path(tempfile.mkdtemp(prefix='fork-notice-probe-'))
        config, cwd = home / 'config', home / 'cwd'
        cwd.mkdir()
        source, fork = str(uuid.uuid4()), str(uuid.uuid4())
        project = config / 'projects' / re.sub(r'[^a-zA-Z0-9]', '-', str(cwd.resolve()))
        project.mkdir(parents=True)
        (project / f'{source}.jsonl').write_text(_conversation(str(cwd.resolve()), source), encoding='utf-8')
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(config), 'LANG': 'C.UTF-8',
               'DISABLE_AUTOUPDATER': '1', 'DISABLE_TELEMETRY': '1', 'DISABLE_ERROR_REPORTING': '1',
               'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
               SOURCE_ALIVE_ENV: source_alive_value(fork, _PROBE_BOUNDARY)}
        process = await asyncio.create_subprocess_exec(
            cli, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
            '--setting-sources', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '',
            '--model', 'haiku', '--resume', source, '--fork-session', '--session-id', fork,
            cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        out, _ = await asyncio.wait_for(process.communicate(), budget)
        return judge(out.decode('utf-8', errors='replace'))
    except asyncio.TimeoutError:
        return {'ok': False, 'reason': f'its check did not finish in {budget:g} s'}
    except Exception as error:
        return {'ok': False, 'reason': f'its check could not run ({type(error).__name__})'}
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
                await process.wait()
            except ProcessLookupError:
                pass
        if home is not None:
            shutil.rmtree(home, ignore_errors=True)
