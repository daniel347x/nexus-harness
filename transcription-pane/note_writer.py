"""Claude writes the note: one sealed, one-shot Claude Code call on Dan's Max subscription (POST /api/note-writer).

The Edit Note window builds the prompt (its words live in static/refine-defaults.js, beside the other Refine prompts) and
posts it here; this module runs the installed Claude Code CLI once and answers the model's text or a plain error:

- the binary is the pinned Linux install (``claude_headless.launch.CLI``), in print mode, the prompt on stdin;
- sealed: ``--no-session-persistence`` (no transcript is written, so the call is never a session in the Claude host,
  Programs, 📦 History, trimming or oc.sh views, and ``oc.sh claude_usage`` does not count it), ``--safe-mode``, no
  setting sources, hooks off, no MCP servers, no tools, no slash commands, no Chrome, nothing that can prompt; one fixed
  private scratch working directory (WORKDIR), so the login's own config gains at most one project entry;
- the login is the account selected for new work (``accounts.capture_selection``, under the account-switch gate: a
  switch in progress refuses with 409 instead of racing it), applied to a sanitized environment
  (``launch.sanitize_environment`` drops every API key, auth token, provider switch and base URL, so there is no API-key
   route to fall back to); the CLI's init frame must report the literal ``apiKeySource: 'none'``, no tools and no MCP servers, else the
  process is stopped and the call refused;
- a time limit (TIME_LIMIT): the process group is killed when it passes, when the page goes away (``gone``: its Cancel or
  a closed window ends the request's connection), or on any failure; nothing outlives the request.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

from claude_headless.accounts import account_environment, capture_selection, transition_lock
from claude_headless.launch import CLI, sanitize_environment

MODEL = re.compile(r'claude-(?:opus|sonnet|haiku|fable)-[0-9]+(?:-[0-9]+)*')
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
TIME_LIMIT = 300            # seconds for the whole call
SYSTEM_LIMIT = 64 * 1024    # UTF-8 bytes; the system prompt is one argv string (Linux caps one at 128 KiB)
BODY_LIMIT = 8 * 1024 * 1024
ERROR_LIMIT = 400           # characters of a CLI error shown to the page
WORKDIR = Path.home() / '.local/state/opencode-companion/transcription-pane/note-writer'


class WriterError(Exception):
    """A plain refusal or failure: the HTTP code, a status word and words the page shows as they are."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def argv(model, effort, system, cli=CLI):
    """The one fixed argument vector: print mode, sealed, the prompt on stdin, one stream-json reply."""
    return [cli, '-p', '--model', model, '--effort', effort, '--system-prompt', system,
            '--input-format', 'text', '--output-format', 'stream-json', '--verbose',
            '--no-session-persistence', '--safe-mode', '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
            '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '', '--disable-slash-commands',
            '--no-chrome', '--permission-mode', 'dontAsk', '--permission-prompts', 'none']


def environment(account, base=None):
    """The selected login's environment, after sanitization (no API key, token, provider or base-URL override)."""
    env = account_environment(sanitize_environment(os.environ if base is None else base)[0], account)
    env.update(DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
    return env


def stop(process, grace=2.0):
    """Ends the call's whole process group (TERM, then KILL) and reaps it; the leader is never reaped before the kill,
    so its group id cannot have been reused."""
    if process.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _plain(text):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= ERROR_LIMIT else text[:ERROR_LIMIT - 1] + '…'


def _unsealed(init):
    """Why an init frame lacks the literal subscription witness or the existing no-tools/MCP seal, or None."""
    if init.get('apiKeySource') != 'none':
        return 'Claude Code did not prove the subscription login (apiKeySource must be none, never an API key); nothing was sent back'
    if init.get('tools') or init.get('mcp_servers'):
        return 'Claude Code started with tools or MCP servers; refused'
    return None


# @beacon[
#   id=opc-pane@note_writer.write,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Claude writes the note: ONE sealed, one-shot Claude Code call on Dan's Max subscription for the Edit Note window. Validates the model (claude-opus/sonnet/haiku/fable-N…) and effort (low…max) and the prompt sizes; captures the account selected for new work under the account-switch gate (capture_selection; a switch in progress is 409, never raced) and spawns the pinned CLI under the gate's shared side in print mode with the prompt on stdin, --no-session-persistence (never a session anywhere, never in claude_usage), --safe-mode, no setting sources, hooks off, no MCP, no tools, no slash commands, no Chrome, dontAsk with no prompts, in its own process group in a fixed private scratch folder, the environment sanitized (no API key or token) then given the selected login. Requires an explicit literal apiKeySource none in the init frame (missing, null and other values fail), no tool or MCP server, both while waiting and after exit; the route reports that actual witness without an absence fallback. Kills the group past TIME_LIMIT, when gone() says the page went away, or on any failure. Answers {text, model, effort, account, seconds, usage, route} or raises WriterError with a plain message (a CLI error's own words, bounded; never stderr).,
# ]
def write(system, user, model, effort, *, gone=None, limit=TIME_LIMIT, cli=CLI, workdir=None, select=capture_selection,
          gate=transition_lock, base_env=None, clock=time.monotonic):
    """Runs the one call; answers text and the actual literal subscription witness, or raises WriterError."""
    if not isinstance(model, str) or not MODEL.fullmatch(model):
        raise WriterError(400, 'schema', 'model must be a Claude model id (claude-opus-5-5, claude-sonnet-5-5, …)')
    if effort not in EFFORTS:
        raise WriterError(400, 'schema', 'thinking must be one of ' + ', '.join(EFFORTS))
    if not isinstance(system, str) or not system.strip() or len(system.encode('utf-8')) > SYSTEM_LIMIT or '\0' in system:
        raise WriterError(400, 'schema', 'the system prompt must be text up to 64 KiB')
    if not isinstance(user, str) or not user.strip():
        raise WriterError(400, 'schema', 'the prompt is empty')
    try:
        account = select()
    except RuntimeError:
        raise WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles') from None
    except (OSError, ValueError):
        raise WriterError(503, 'account', 'the Claude account selected for new work could not be read') from None
    folder = Path(workdir) if workdir is not None else WORKDIR
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise WriterError(503, 'cli', 'the note writer has no scratch folder') from None
    started = clock()
    try:
        with gate(shared=True):
            process = subprocess.Popen(argv(model, effort, system, cli), cwd=str(folder), env=environment(account, base_env),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
    except RuntimeError:
        raise WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles') from None
    except OSError:
        raise WriterError(503, 'cli', 'Claude Code could not be started') from None
    seen = {'init': None, 'result': None, 'text': []}

    def feed():
        try:
            process.stdin.write(user.encode('utf-8'))
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

    def read():
        for line in process.stdout:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get('type') == 'system' and frame.get('subtype') == 'init' and seen['init'] is None:
                seen['init'] = frame
            elif frame.get('type') == 'result':
                seen['result'] = frame
            elif frame.get('type') == 'assistant':
                for block in (frame.get('message') or {}).get('content') or []:
                    if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str):
                        seen['text'].append(block['text'])

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=read, daemon=True)]
    for thread in threads:
        thread.start()
    stopped = None
    try:
        while True:
            try:
                process.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            why = _unsealed(seen['init']) if seen['init'] is not None else None
            if why:
                stopped = WriterError(502, 'route', why)
            elif clock() - started > limit:
                stopped = WriterError(504, 'timeout', f'Claude did not finish within {limit} s; stopped')
            elif gone is not None and gone():
                stopped = WriterError(499, 'gone', 'the page went away; stopped')
            if stopped:
                break
    finally:
        stop(process)
        for thread in threads:
            thread.join(timeout=5)
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    if stopped:
        raise stopped
    init, result = seen['init'], seen['result']
    if init is None:
        raise WriterError(502, 'cli', f'Claude Code ended (exit {process.returncode}) without starting the call')
    why = _unsealed(init)
    if why:
        raise WriterError(502, 'route', why)
    if result is None:
        raise WriterError(502, 'cli', f'Claude Code ended (exit {process.returncode}) without a reply')
    if result.get('is_error') or result.get('subtype') != 'success':
        said = result.get('result') if isinstance(result.get('result'), str) and result['result'].strip() else result.get('subtype')
        raise WriterError(502, 'claude', 'Claude Code: ' + _plain(said or 'the call failed'))
    text = result.get('result') if isinstance(result.get('result'), str) else ''.join(seen['text'])
    if not text.strip():
        raise WriterError(502, 'claude', 'Claude answered with no text')
    usage = result.get('usage') if isinstance(result.get('usage'), dict) else {}
    return {'text': text, 'model': init.get('model') or model, 'effort': effort, 'account': account.get('label'),
            'seconds': round(clock() - started, 1), 'durationMs': result.get('duration_ms'),
            'usage': {key: usage.get(key) for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                                                      'cache_creation_input_tokens')},
             'route': {'apiKeySource': init['apiKeySource'], 'tools': len(init.get('tools') or []),
                      'mcpServers': len(init.get('mcp_servers') or [])}}
