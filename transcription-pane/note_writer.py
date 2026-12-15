"""The shared one-shot writer (POST /api/note-writer).

The Claude route below is unchanged. A crunch-gated OpenCode stateless text
stopgap combines instructions and material, returns no usage or native receipt,
and cannot prove cancellation after a client timeout or disconnect.

The Edit Note window builds the prompt (its words live in static/refine-defaults.js, beside the other Refine prompts) and
posts it here; this module runs the installed Claude Code CLI once and answers the model's text or a plain error:

- the binary is the pinned Linux install (``claude_headless.launch.CLI``), in print mode, the prompt on stdin;
- sealed: ``--no-session-persistence`` (no transcript is written, so the call is never a session in the Claude host,
  Programs, 📦 History, trimming or oc.sh views, and ``oc.sh claude_usage`` does not count it), ``--safe-mode``, no
  setting sources, hooks off, no MCP servers, no tools, no slash commands, no Chrome, nothing that can prompt; one fixed
  private scratch working directory (WORKDIR), so the login's own config gains at most one project entry;
- capture the account selected for new work once under the existing switch gate. Keep its exact annual enrollment in
  memory, or use a verified monthly login for that same account if the annual capture is unavailable. An unregistered
  legacy account keeps its stored route. The print child starts under the shared gate, in a sanitized environment;
- the annual route checks first-party token auth in the same environment before print mode. All print calls need the
  literal ``apiKeySource: 'none'`` init witness, no tools or MCP servers, and a successful result. Contradictory native
  evidence is not accepted; raw diagnostics are never published;
- a time limit (TIME_LIMIT): the process group is killed when it passes, when the page goes away (``gone``: its Cancel or
  a closed window ends the request's connection), or on any failure; nothing outlives the request.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from types import MappingProxyType

from claude_headless.accounts import account_environment, capture_selection, login_health, transition_lock
from claude_headless.annual_enrollment import AnnualCredentialUnavailable, capture_launch_credential
from claude_headless.launch import CLI, _with_annual_token, _without_annual_overrides, sanitize_environment
import model_catalog  # the one models catalog: no model or effort list lives here

TIME_LIMIT = 300            # seconds for the whole call
SYSTEM_LIMIT = 64 * 1024    # UTF-8 bytes; the system prompt is one argv string (Linux caps one at 128 KiB)
BODY_LIMIT = 8 * 1024 * 1024
WORKDIR = Path.home() / '.local/state/opencode-companion/transcription-pane/note-writer'


class WriterError(Exception):
    """A plain refusal or failure: the HTTP code, a status word, a stable detail code and words the page shows as they are."""

    def __init__(self, code, status, message, *, detail_code: str | None = None):
        super().__init__(message)
        self.code, self.status, self.detail_code = code, status, detail_code


# @beacon[
#   id=note-writer@parse_choice,
#   slice_labels=opc-pane,opc-boom,opc-agents-prompts,
#   kind=ast,
#   comment=Parse every sealed caller's shared Claude (validated against the one config/models.json catalog's Claude id pattern and canonical efforts) or crunch-enabled OpenCode model and effort grammar; preserve legacy levels and reject conflicting embedded effort without inventing a second writer selection rule.,
# ]
def parse_choice(value, default_effort='high'):
    """The sealed writer's model grammar; the public OpenCode stopgap is crunch-gated."""
    text = str(value or '').strip()
    model, sep, effort = text.rpartition(':')
    if not sep:
        model, effort = text, default_effort
    model, effort = model.strip().removeprefix('anthropic/'), effort.strip().lower()
    if '/' in model:
        from claude_crunch import policy
        from oc_client import parse_model_ref
        if policy().get('sealed_opencode') is not True:
            raise ValueError('use a Claude model id; the OpenCode sealed stopgap is not enabled')
        ref = parse_model_ref(model)
        embedded = ref.get('variant')
        if embedded and sep and embedded != effort:
            raise ValueError('model thinking conflicts with the supplied level')
        effort = embedded or effort
        model = f"{ref['providerID']}/{ref['id']}"
    elif not model_catalog.is_valid_claude_max_model(model, allow_family_alias=False):
        raise ValueError('use a Claude model id or an enabled provider/model reference')
    efforts = model_catalog.canonical_efforts()
    if effort not in efforts:
        raise ValueError('thinking must be one of ' + ', '.join(efforts))
    return model, effort


@dataclass(frozen=True, slots=True)
class OpenCodeRoute:
    """Requested public model route, not a captured credential or a native receipt."""
    model: str
    backend: str = 'opencode'


@dataclass(frozen=True, slots=True)
class WriterRoute:
    """An in-memory writer choice, not a host ticket or a serializable run field."""

    account: MappingProxyType = field(repr=False)
    annual: object = field(default=None, repr=False)
    monthly_identity: str | None = field(default=None, repr=False)

    @property
    def binding(self):
        """Give quota only the route facts it can match, never the capture or comparison input."""
        return {'mode': 'annual_oauth' if self.annual is not None else 'stored_oauth',
                'label': self.account['label'],
                'revision': self.annual.revision if self.annual is not None else None}


# @beacon[
#   id=opc-pane@capture_route,
#   slice_labels=opc-pane,opc-boom,opc-claude-seats,
#   kind=ast,
#   comment=Capture the requested OpenCode route without Claude account reads when the crunch stopgap is enabled; otherwise retain the selected Claude account annual revision and verified monthly fallback through admission and print spawn.,
# ]
def capture_route(*, model=None, select=None, cli=None, base_env=None, gate=None, gone=None, deadline=None, clock=time.monotonic):
    """Keep the requested OpenCode route or one exact Claude selection and its verified fallback."""
    if model and '/' in model:
        selected, _ = parse_choice(model)
        return OpenCodeRoute(selected)
    try:
        account = capture_selection(for_launch=True) if select is None else select()
    except RuntimeError:
        raise WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles', detail_code='claude_account_switching') from None
    except (OSError, ValueError, TypeError, AttributeError):
        raise WriterError(503, 'account', 'the Claude account selected for new work could not be read', detail_code='claude_account_unreadable') from None
    try:
        captured = MappingProxyType({key: account.get(key) for key in ('label', 'config_dir', 'identity',
                                                                       'login_at', 'epoch')})
        annual = capture_launch_credential(captured['label'])
    except AnnualCredentialUnavailable as unavailable:
        from claude_headless.host import _annual_native_identity, safe_auth, subscription_problems

        raw, code = _native_status(environment(captured, base_env), cli or CLI, gate or transition_lock, gone,
                                   deadline if deadline is not None else clock() + TIME_LIMIT, clock)
        email = raw.get('email')
        auth = safe_auth(raw)
        auth['apiKey'] = bool(raw.get('apiKey')) or raw.get('apiKeySource') not in (None, 'none')
        if (code != 0 or auth.get('authMethod') != 'claude.ai' or raw.get('auth_conflict')
                or not isinstance(email, str) or email.casefold() != unavailable.expected_email
                or subscription_problems(auth)
                or login_health(captured, raw)['usable_for_new_work'] is False):
            raise WriterError(502, 'route', 'Claude Code did not verify the same account on the monthly fallback', detail_code='writer_route_mismatch') from None
        logging.getLogger(__name__).warning(
            'Claude %s: annual credential could not be captured; using the verified monthly login for this call.',
            captured['label'])
        return WriterRoute(captured, monthly_identity=_annual_native_identity(email))
    except (OSError, ValueError, TypeError, AttributeError):
        raise WriterError(503, 'account', 'the selected Claude credential could not be read', detail_code='claude_account_unreadable') from None
    return WriterRoute(captured, annual)


def argv(model, effort, system, cli=CLI):
    """The one fixed argument vector: print mode, sealed, the prompt on stdin, one stream-json reply."""
    return [cli, '-p', '--model', model, '--effort', effort, '--system-prompt', system,
            '--input-format', 'text', '--output-format', 'stream-json', '--verbose',
            '--no-session-persistence', '--safe-mode', '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
            '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '', '--disable-slash-commands',
            '--no-chrome', '--permission-mode', 'dontAsk', '--permission-prompts', 'none']


def environment(account, base=None):
    """Build the captured folder's environment without inherited auth, provider or billing overrides."""
    env = account_environment(_without_annual_overrides(sanitize_environment(base)[0]), account)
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


def _native_status(env, cli, gate, gone, deadline, clock):
    """Read the native route status without provider work, diagnostics, or a held transition lock."""
    try:
        with gate(shared=True):
            process = subprocess.Popen([cli, '--debug-to-stderr', 'auth', 'status', '--json'], env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
    except RuntimeError:
        raise WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles', detail_code='claude_account_switching') from None
    except (OSError, ValueError):
        raise WriterError(503, 'cli', 'Claude Code could not check the selected authentication route', detail_code='claude_cli_failed') from None
    try:
        while True:
            try:
                out, _ = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if gone is not None and gone():
                    raise WriterError(499, 'gone', 'the page went away; stopped', detail_code='writer_cancelled_gone') from None
                if clock() > deadline:
                    raise WriterError(504, 'timeout', 'Claude did not finish checking the selected route; stopped', detail_code='claude_writer_timeout') from None
        try:
            raw = json.loads(out)
        except (ValueError, UnicodeError):
            raw = None
        if not isinstance(raw, dict):
            raise WriterError(502, 'route', 'Claude Code did not provide usable authentication route evidence', detail_code='writer_route_mismatch')
        return raw, process.returncode
    finally:
        stop(process)
        process.stdout.close()


def _unsealed(init, *, annual_auth=None, monthly_identity=None):
    """Check the print seal and any facts the print process actually supplies about the verified route."""
    if init.get('apiKeySource') != 'none':
        return 'Claude Code did not prove the subscription login (apiKeySource must be none, never an API key); nothing was sent back'
    if init.get('tools') or init.get('mcp_servers'):
        return 'Claude Code started with tools or MCP servers; refused'
    # Print mode is not SDK initialize. Use the same contradiction checks for facts that are actually
    # present, without requiring an SDK-only account block or treating absence as route evidence.
    if annual_auth is not None:
        from claude_headless.host import _annual_initialize
        if not (_annual_initialize(init, annual_auth)['accepted']
                and _annual_initialize({'account': init}, annual_auth)['accepted']):
            return 'Claude Code contradicted the verified annual subscription route'
    elif monthly_identity is not None:
        from claude_headless.host import _annual_account_evidence
        account = init.get('account')
        for facts in (init, account if isinstance(account, dict) else {}):
            if (facts.get('apiProvider') not in (None, 'firstParty') or facts.get('authMethod') not in (None, 'claude.ai')
                    or facts.get('apiKeySource') not in (None, 'none') or facts.get('apiKey') or facts.get('tokenSource')
                    or facts.get('auth_conflict') or 'mismatch' in _annual_account_evidence(facts, monthly_identity).values()):
                return 'Claude Code contradicted the verified monthly subscription route'
    return None


# @beacon[
#   id=note-writer@_parse_writer_result,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Recognizes one typed WriterResult in a reply's text: schema_version 1 with a valid note_parts list (kind, authorship_source, text, source_refs). Returns only the typed fields, or None for ordinary prose, so the writer's own text and route evidence stay exactly as they were.,
# ]
def _parse_writer_result(text):
    """The typed fields of one WriterResult reply, or None; never rewrites the reply's own text."""
    try:
        parsed = json.loads(text.strip())
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(parsed, dict) or parsed.get('schema_version') != 1 or type(parsed.get('schema_version')) is not int:
        return None
    parts = parsed.get('note_parts')
    if not isinstance(parts, list) or not parts or not all(
            isinstance(part, dict)
            and part.get('kind') in ('dan', 'summary', 'overview')
            and part.get('authorship_source') in ('human_typed', 'writer_structured', 'model_verified')
            and isinstance(part.get('text'), str)
            and isinstance(part.get('source_refs'), list)
            for part in parts):
        return None
    return {name: parsed[name] for name in ('schema_version', 'outcome', 'reply_blocks', 'note_parts',
                                            'feedback', 'omissions', 'diagnostics') if name in parsed}


# @beacon[
#   id=opc-pane@note_writer.write,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Shared sealed writer for notes Read Aloud and Refine: preserve exact system and user strings on the captured Claude login, with optional Refine output allowance passed through CLAUDE_CODE_MAX_OUTPUT_TOKENS to the same print call. Existing callers omit it. Model catalog account selection cancellation plain failures and the crunch-gated explicit OpenCode route remain unchanged; no writer-level retry or API fallback.,
# ]
def write(system, user, model, effort, *, gone=None, limit=TIME_LIMIT, cli=None, workdir=None, select=None,
          gate=None, base_env=None, clock=time.monotonic, route=None, output_tokens=None):
    """Run the exact prompt on the selected route, optionally preserving Refine's native output allowance."""
    if output_tokens is not None and (type(output_tokens) is not int or output_tokens <= 0):
        raise WriterError(400, 'schema', 'output tokens must be a positive integer', detail_code='writer_invalid_request')
    efforts = model_catalog.canonical_efforts()
    if effort not in efforts:
        raise WriterError(400, 'schema', 'thinking must be one of ' + ', '.join(efforts), detail_code='writer_invalid_request')
    try:
        model, effort = parse_choice(f'{model}:{effort}')
    except (ValueError, TypeError):
        raise WriterError(400, 'schema', 'model must be a Claude model id or an enabled OpenCode provider/model', detail_code='writer_invalid_request') from None
    if not isinstance(system, str) or not system.strip() or len(system.encode('utf-8')) > SYSTEM_LIMIT or '\0' in system:
        raise WriterError(400, 'schema', 'the system prompt must be text up to 64 KiB', detail_code='writer_invalid_request')
    if not isinstance(user, str) or not user.strip():
        raise WriterError(400, 'schema', 'the prompt is empty', detail_code='writer_invalid_request')
    if '/' in model:
        return _write_opencode(system, user, model, effort, gone=gone, limit=limit, clock=clock, route=route)
    cli, gate = cli or CLI, gate or transition_lock
    started = clock()
    if route is None:
        route = capture_route(select=select, cli=cli, base_env=base_env, gate=gate, gone=gone,
                              deadline=started + limit, clock=clock)
    account = route.account
    folder = Path(workdir) if workdir is not None else WORKDIR
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise WriterError(503, 'cli', 'the note writer has no scratch folder', detail_code='claude_cli_failed') from None
    try:
        env = environment(account, base_env)
    except (TypeError, ValueError):
        raise WriterError(503, 'cli', 'Claude Code could not prepare the selected route', detail_code='claude_cli_failed') from None
    if output_tokens is not None:
        env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] = str(output_tokens)
    command = argv(model, effort, system, cli)
    annual_auth = None
    if route.annual is not None:
        from claude_headless.host import _annual_auth

        env = _with_annual_token(env, route.annual)
        raw, code = _native_status(env, cli, gate, gone, started + limit, clock)
        try:
            annual_auth = _annual_auth(raw, code, route.annual)
        except RuntimeError:
            raise WriterError(502, 'route', 'Claude Code did not verify the enrolled first-party annual route', detail_code='writer_route_mismatch') from None
        finally:
            del raw
    if annual_auth is not None or route.monthly_identity is not None:
        command.insert(1, '--debug-to-stderr')
        if gone is not None and gone():
            raise WriterError(499, 'gone', 'the page went away; stopped', detail_code='writer_cancelled_gone')
        if clock() - started > limit:
            raise WriterError(504, 'timeout', f'Claude did not finish within {limit} s; stopped', detail_code='claude_writer_timeout')
    try:
        with gate(shared=True):
            process = subprocess.Popen(command, cwd=str(folder), env=env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
    except RuntimeError:
        raise WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles', detail_code='claude_account_switching') from None
    except (OSError, ValueError):
        raise WriterError(503, 'cli', 'Claude Code could not be started', detail_code='claude_cli_failed') from None
    finally:
        del env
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
            elif frame.get('type') == 'assistant' and isinstance(message := frame.get('message'), dict):
                blocks = message.get('content')
                for block in blocks if isinstance(blocks, list) else ():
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
            why = (_unsealed(seen['init'], annual_auth=annual_auth, monthly_identity=route.monthly_identity)
                   if seen['init'] is not None else None)
            if why:
                stopped = WriterError(502, 'route', why, detail_code='writer_route_mismatch')
            elif clock() - started > limit:
                stopped = WriterError(504, 'timeout', f'Claude did not finish within {limit} s; stopped', detail_code='claude_writer_timeout')
            elif gone is not None and gone():
                stopped = WriterError(499, 'gone', 'the page went away; stopped', detail_code='writer_cancelled_gone')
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
        raise WriterError(502, 'cli', f'Claude Code ended (exit {process.returncode}) without starting the call', detail_code='claude_cli_failed')
    why = _unsealed(init, annual_auth=annual_auth, monthly_identity=route.monthly_identity)
    if why:
        raise WriterError(502, 'route', why, detail_code='writer_route_mismatch')
    if result is None:
        raise WriterError(502, 'cli', f'Claude Code ended (exit {process.returncode}) without a reply', detail_code='claude_cli_failed')
    if process.returncode != 0 or result.get('is_error') or result.get('subtype') != 'success':
        raise WriterError(502, 'claude', 'Claude Code did not complete the call', detail_code='claude_writer_failed')
    text = result.get('result') if isinstance(result.get('result'), str) else ''.join(seen['text'])
    if route.annual is not None and route.annual.token in text:
        raise WriterError(502, 'claude', 'Claude Code did not return a usable reply', detail_code='claude_writer_failed')
    if not text.strip():
        raise WriterError(502, 'claude', 'Claude answered with no text', detail_code='claude_empty_text')
    usage = result.get('usage') if isinstance(result.get('usage'), dict) else {}
    actual_model = init.get('model')
    actual_valid = isinstance(actual_model, str) and model_catalog.is_valid_claude_max_model(actual_model)
    reply = {'text': text, 'model': actual_model if actual_valid else model,
             'effort': effort, 'account': account.get('label'),
             'seconds': round(clock() - started, 1),
             'durationMs': result['duration_ms'] if type(result.get('duration_ms')) is int else None,
             'usage': {key: usage[key] if type(usage.get(key)) is int else None
                       for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                                   'cache_creation_input_tokens')},
             'route': {'apiKeySource': init['apiKeySource'], 'tools': len(init.get('tools') or []),
                       'mcpServers': len(init.get('mcp_servers') or [])}}
    typed = _parse_writer_result(text)
    if typed is not None:  # Additive only: the reply's own text and route evidence stay intact.
        reply.update(typed)
    return reply


# @beacon[
#   id=note-writer@_write_opencode,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Use public stateless generation on the exact model and effort; only a matching pre-generation ModelNotFoundError can wait for the base-config catalog and replay once within the original budget. Preserve typed upstream errors; never replay provider or ambiguous failures. Usage and native cancellation receipts remain unavailable; every refusal carries a closed detail_code (empty text, post-replay 404, HTTP code, transport, budget, catalog or cancellation) while the cold-404 catalog wait and its single replay are unchanged, and a typed WriterResult reply keeps its note_parts beside the unchanged text.,

# ]
def _write_opencode(system, user, model, effort, *, gone, limit, clock, route):
    """One stateless call, plus one catalog-confirmed cold-model replay; no session or agent turn."""
    from background_seat_policy import check_launch
    from oc_client import oc_models, oc_request, parse_model_ref
    import gpt62_launch_guard
    ref = parse_model_ref(model)
    ref['variant'] = effort
    check_launch(model=ref, launcher='oc_view.sealed')
    gpt62_launch_guard.check_launch(ref)
    if route is not None and (not isinstance(route, OpenCodeRoute) or route.model != model):
        raise WriterError(502, 'route', 'the writer route does not match its requested OpenCode model', detail_code='writer_route_mismatch')
    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; no call started', detail_code='writer_cancelled_gone')
    started = clock()
    deadline = started + limit
    prompt = system + '\n\n--- User material ---\n\n' + user
    failure = f'OpenCode model {model}#{effort}'
    for attempt in range(2):
        remaining = deadline - clock()
        if remaining <= 0:
            raise WriterError(502, 'opencode', f'{failure}; the original {limit:g} s call budget was exhausted', detail_code='opencode_budget_exhausted')
        if gone is not None and gone():
            raise WriterError(499, 'gone', 'the page went away; no generation started', detail_code='writer_cancelled_gone')
        try:
            code, answer = oc_request('POST', '/api/experimental/generate/text',
                                      {'model': ref, 'prompt': prompt}, timeout=remaining)
        except Exception as error:
            raise WriterError(502, 'opencode', f'The OpenCode call for {model}#{effort} could not be read '
                              f'({type(error).__name__}: {error}); server completion is unknown', detail_code='opencode_transport_error') from None
        if gone is not None and gone():
            raise WriterError(499, 'gone', 'the page went away; the stateless call has no native cancellation receipt', detail_code='writer_cancelled_gone')
        text = answer.get('text') if isinstance(answer, dict) else None
        if code == 200 and isinstance(text, str) and text.strip():
            break
        failure = f'OpenCode returned no usable text for {model}#{effort} (HTTP {code})'
        if answer is not None:
            failure += ': ' + json.dumps(answer, ensure_ascii=False)
        if (attempt or code != 404 or not isinstance(answer, dict) or answer.get('_tag') != 'ModelNotFoundError'
                or answer.get('providerID') != ref['providerID'] or answer.get('modelID') != ref['id']):
            raise WriterError(
                502, 'opencode', failure,
                detail_code=(
                    'opencode_empty_text' if code == 200
                    else 'opencode_model_not_ready_404'
                    if (attempt and code == 404 and isinstance(answer, dict)
                        and answer.get('_tag') == 'ModelNotFoundError'
                        and answer.get('providerID') == ref['providerID']
                        and answer.get('modelID') == ref['id'])
                    else f'opencode_http_{code}'
                ),
            )

        # Generate.text uses Global.config, not the caller's working Location. These are the native XDG defaults.
        directory = os.environ.get('OPENCODE_CONFIG_DIR') or str(
            Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'opencode')
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                raise WriterError(502, 'opencode', f'{failure}; model readiness exhausted the original {limit:g} s call budget', detail_code='opencode_budget_exhausted')
            if gone is not None and gone():
                raise WriterError(499, 'gone', 'the page went away while waiting for model readiness; no generation started', detail_code='writer_cancelled_gone')
            try:
                catalog = oc_models(directory, timeout=remaining)
            except Exception as error:
                raise WriterError(502, 'opencode', f'{failure}; the base-config model catalog could not be read '
                                  f'({type(error).__name__}: {error})', detail_code='opencode_catalog_unreadable') from None
            if not isinstance(catalog, list):
                raise WriterError(502, 'opencode', f'{failure}; the base-config model catalog was not a model list', detail_code='opencode_catalog_unreadable')
            if clock() >= deadline:
                raise WriterError(502, 'opencode', f'{failure}; model readiness exhausted the original {limit:g} s call budget', detail_code='opencode_budget_exhausted')
            if any(isinstance(row, dict) and row.get('providerID') == ref['providerID'] and row.get('id') == ref['id']
                   and row.get('enabled') is True for row in catalog):
                break
            time.sleep(min(0.25, max(0, deadline - clock())))
    reply = {'text': text, 'model': model, 'effort': effort, 'account': None,
             'seconds': round(clock() - started, 1), 'durationMs': None, 'usage': {},
             'route': {'backend': 'opencode', 'operation': 'experimental.generate.text',
                       'stateless': True, 'tools': 0, 'mcpServers': 0, 'system': 'combined prompt',
                       'modelEvidence': 'requested', 'usageAvailable': False,
                       'cancellation': 'no native cancellation receipt; server completion after disconnect is unknown'}}
    typed = _parse_writer_result(text)
    if typed is not None:  # Additive only: the reply's own text and route evidence stay intact.
        reply.update(typed)
    return reply
