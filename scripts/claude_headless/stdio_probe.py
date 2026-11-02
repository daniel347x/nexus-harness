"""A credential-free behavioural check of the installed binary's FIFO/file stdio, never its version.

No user frame, login, tools or MCP. This proves transport only, not model/tool/background continuity.
The host caches the verdict in memory per binary_identity; failure loses warm continuity, never launch.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import tempfile
from types import SimpleNamespace
import uuid

from . import channels
from .store import private_dir

PROBE_BUDGET_SECONDS = 60


async def _exchange(process, subtype, tail):
    rid = str(uuid.uuid4())
    process.stdin.write((json.dumps({'type': 'control_request', 'request_id': rid,
                                     'request': {'subtype': subtype}}) + '\n').encode())
    await process.stdin.drain()
    while True:
        boundary = tail.find(b'\n')
        if boundary >= 0:
            raw = bytes(tail[:boundary])
            del tail[:boundary + 1]
            try:
                frame = json.loads(raw)
            except (ValueError, UnicodeError):
                continue
            response = frame.get('response') if isinstance(frame, dict) else None
            if (frame.get('type') if isinstance(frame, dict) else None) != 'control_response' or not isinstance(response, dict):
                continue
            if response.get('request_id') != rid:
                continue
            if response.get('subtype') != 'success':
                raise RuntimeError(f'{subtype} did not answer success')
            return
        chunk = await process.stdout.read(65536)
        if not chunk:
            raise EOFError(f'{subtype} had no correlated reply')
        tail.extend(chunk)


async def _dispose(process):
    """Only this check's Popen child; remove pidfd observation before the cleanup-only waitpid reaper."""
    if process.pidfd is not None:
        process.loop.remove_reader(process.pidfd)
        os.close(process.pidfd)
        process.pidfd = None
    if process.returncode is None:
        try:
            os.kill(process.pid, signal.SIGKILL)  # exact owned, unreaped Popen child, never a fleet PID
        except ProcessLookupError:
            pass
        # Also cleans up when pidfd setup itself failed; never block the host loop on waitpid.
        await asyncio.to_thread(process.popen.wait)
    process.stdin.close()
    try:
        await process.stdin.wait_closed()
    except (BrokenPipeError, ConnectionResetError):
        pass
    process.close_readers()


# @beacon[
#   id=opc@stdio_probe.probe,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Credential-free 60 s FIFO/file check through channels.spawn: isolated home, no user/tools/MCP, correlated initialize/get_settings/end_session and exit. Failure or interruption cleans only its owned PID; even a cleanup error returns a negative verdict, never a native-work refusal or version rule.,
# ]
async def probe(cli, budget=PROBE_BUDGET_SECONDS):
    """Return {ok, reason}; isolated protocol messages only, with no auth or model call and no version policy."""
    home = process = tail_task = lock_fd = None
    try:
        home = Path(tempfile.mkdtemp(prefix='claude-stdio-probe-'))
        config, cwd, run = home / 'config', private_dir(home / 'cwd'), private_dir(home / 'run')
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(config), 'LANG': 'C.UTF-8',
               'DISABLE_AUTOUPDATER': '1', 'DISABLE_TELEMETRY': '1', 'DISABLE_ERROR_REPORTING': '1',
               'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}
        argv = [cli, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                '--setting-sources', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                '--tools', '', '--model', 'haiku', '--session-id', str(uuid.uuid4())]
        from .host import owner_lock
        lock_fd = owner_lock(home / 'owner.lock')
        process = channels.spawn(argv, run_dir=run, cwd=str(cwd), env=env, lock_fd=lock_fd)
        process.start()
        # The same one shared tick, scoped to this temporary check, not a timer per native generation.
        tail_task = asyncio.create_task(channels.tail_tick(SimpleNamespace(
            sessions={'probe': SimpleNamespace(process=process)})))

        async def check():
            await process.connect()
            tail = bytearray()
            for subtype in ('initialize', 'get_settings', 'end_session'):
                await _exchange(process, subtype, tail)
            await process.wait()  # end_session success alone is not exit
        await asyncio.wait_for(check(), budget)
        return {'ok': True, 'reason': None}
    except asyncio.TimeoutError:
        return {'ok': False, 'reason': f'its stdio check did not finish in {budget:g} s'}
    except asyncio.CancelledError:
        return {'ok': False, 'reason': 'its stdio check was interrupted'}
    except Exception as error:
        return {'ok': False, 'reason': f'its stdio check could not run ({type(error).__name__})'}
    finally:
        cleanup_error = None
        if tail_task is not None:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
        try:
            if process is not None:
                await _dispose(process)
        except Exception as error:
            cleanup_error = type(error).__name__
        finally:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError as error:
                    cleanup_error = type(error).__name__
            if home is not None:
                shutil.rmtree(home, ignore_errors=True)
        if cleanup_error is not None:
            return {'ok': False, 'reason': f'its stdio check cleanup could not finish ({cleanup_error})'}
