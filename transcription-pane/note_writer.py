"""The shared one-shot writer (POST /api/note-writer).

The Edit Note window builds the prompt (its words live in static/refine-defaults.js, beside the
other Refine prompts) and posts it here; this module answers the model's text or a plain error.

The Claude route is one ordinary admitted start through U2-P5 (``oc_seat.dispatch_two_tx`` with
``role='worker'``, ``close_on_done=1``, ``sealed_writer=True``, and optional ``output_tokens``),
reaching H6's extended existing ``Host.launch`` verb: a rowed Claude session whose first deadline
is written in the row's own transaction, keyed by the press's ``operationId`` (``app:note-writer:<id>``),
attested by Dan's verified door (or I-3 session caller), forwarding ``output_tokens`` to
``CLAUDE_CODE_MAX_OUTPUT_TOKENS`` and closing its row in ``finally``. There is no second start
client, no new host IPC verb, no unrowed ``claude -p`` child and no Anthropic API fallback.

The OpenCode route is one stateless ``POST /api/experimental/generate/text`` through RB-3
``backend_for`` and ``background_seat_policy``, failing loudly: it has no session, no tools, no
usage receipt and no native cancellation receipt.

Nothing here runs a child of its own, sleeps, polls, waits out a deadline, captures an account or
guesses a configuration directory.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import time
import uuid

import model_catalog  # the one models catalog: no model or effort list lives here
from claude_headless.launch import validate_one_shot_user as validate_user

_REPO = Path(__file__).resolve().parent.parent
SYSTEM_LIMIT = 64 * 1024    # UTF-8 bytes; the system prompt is one argv string (Linux caps one at 128 KiB)
BODY_LIMIT = 8 * 1024 * 1024

_AUTH_ERROR_CODES = frozenset({
    'cloudflare_access_required',
    'dan_door_required',
    'door_required',
    'not_attested',
    'no_authority',
    'act_not_listed',
    'caller_refused',
    'no_identity',
    'several_identities',
    'missing_caller_identity',
    'caller_not_found',
    'binding_mismatch',
    'parent_not_caller',
})
_SCHEMA_ERROR_CODES = frozenset({
    'invalid_argument',
    'invalid_door',
    'invalid_engine',
})
_CONFLICT_ERROR_CODES = frozenset({
    'close_requested',
    'already_closed',
    'label_in_use',
})
_UNAVAILABLE_ERROR_CODES = frozenset({
    'host_exiting',
    'host_unreachable',
    'no_host',
    'claude_seat_cap_reached',
    'login_not_admitted',
    'quota_exhausted',
    'annual_login_refused',
    'account_mismatch',
    'scope_mismatch',
    'boot_id_unreadable',
    'process_witness_unavailable',
    'program_not_open',
    'not_recorded',
    'excluded_family',
    'excluded_model',
    'not_proved',
    'store_error',
    'store_missing',
})


class WriterError(Exception):
    """A plain refusal or failure: the HTTP code, a status word, a stable detail code and words the page shows as they are."""

    def __init__(self, code, status, message, *, detail_code: str | None = None):
        super().__init__(message)
        self.code, self.status, self.detail_code = code, status, detail_code


# @beacon[
#   id=note-writer@parse_choice,
#   slice_labels=opc-pane,opc-boom,opc-agents-prompts,
#   kind=ast,
#   comment=Parse every sealed caller's shared Claude (validated against the one config/models.json catalog's Claude id pattern and canonical efforts) or OpenCode provider/model and effort grammar; preserve legacy levels and reject conflicting embedded effort without inventing a second writer selection rule.,
# ]
def parse_choice(value, default_effort='high'):
    """The writer's model grammar: a Claude model id, or an OpenCode provider/model reference."""
    text = str(value or '').strip()
    model, sep, effort = text.rpartition(':')
    if not sep:
        model, effort = text, default_effort
    model, effort = model.strip().removeprefix('anthropic/'), effort.strip().lower()
    if '/' in model:
        from oc_client import parse_model_ref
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
class AdmittedReply:
    """One admitted Claude start's own answer: the text and only the evidence it actually carries.

    ``session`` and ``generation`` are the row the start wrote; ``model`` and ``account`` are the
    start's own report and stay None when it did not state them. ``usage`` is the start's own usage
    record, never a reconstruction."""
    text: str
    session: str | None = None
    generation: int | None = None
    model: str | None = None
    account: str | None = None
    duration_ms: int | None = None
    usage: dict | None = None


def _seat_error_to_writer(error) -> WriterError:
    """Map one oc_backend.SeatError into a named WriterError preserving its exact producer code."""
    import oc_backend

    code = error.code if isinstance(getattr(error, 'code', None), str) and error.code else None
    message = str(error)
    if code in _AUTH_ERROR_CODES:
        return WriterError(403, 'auth', message, detail_code=code)
    if code in _SCHEMA_ERROR_CODES:
        return WriterError(400, 'schema', message, detail_code=code)
    if code in _CONFLICT_ERROR_CODES:
        return WriterError(409, 'conflict', message, detail_code=code)
    exit_code = getattr(error, 'exit_code', None)
    if code in _UNAVAILABLE_ERROR_CODES or exit_code in (
        oc_backend.EXIT_NO_HOST,
        oc_backend.EXIT_QUOTA,
        oc_backend.EXIT_CAP,
    ):
        detail = code or (
            'claude_host_unavailable'
            if exit_code == oc_backend.EXIT_NO_HOST
            else 'writer_start_unavailable'
        )
        return WriterError(503, 'unavailable', message, detail_code=detail)
    if getattr(error, 'lost', False):
        return WriterError(502, 'claude', message, detail_code=code or 'claude_host_reply_lost')
    return WriterError(502, 'claude', message, detail_code=code or 'claude_start_failed')


# @beacon[
#   id=opc-pane@note_writer.admitted_start,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=The writer's one Claude seam forwards typed user (plain string or validated semantic text-block list) and optional default-false job intent through dispatch_two_tx and peer-verified Host.launch. Dan-door App callers keep the explicit note_writer act; ordinary callers keep I-3 admission. Sealed output, cancellation, named errors and row-backed model/account replies stay on the same owner.,
# ]
def admitted_start(
    *,
    system,
    user,
    model,
    effort,
    output_tokens=None,
    gone=None,
    operation_id=None,
    door=None,
    attested_job_start: bool = False,
    store=None,
    room=None,
    host=None,
    env=None,
    cwd=None,
    preflight=None,
    catalog=None,
):
    """Start one sealed Claude writer through the existing App, I-3 or explicitly requested listed-job owner."""
    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; no call started', detail_code='writer_cancelled_gone')
    try:
        validated_user = validate_user(user)
    except ValueError as err:
        raise WriterError(400, 'schema', str(err), detail_code='writer_invalid_request') from None
    if operation_id is None:
        op_id = str(uuid.uuid4())
    elif isinstance(operation_id, str) and operation_id.strip():
        op_id = operation_id.strip()
    else:
        raise WriterError(400, 'schema', 'operation_id must be a non-empty string',
                          detail_code='writer_invalid_request')

    import oc_backend
    import oc_seat
    from engine.room import Room
    from engine.store import Store, StoreError

    canonical_model = model if model.startswith('anthropic/') else f'anthropic/{model}'
    eff_cwd = cwd if cwd is not None else str(_REPO)
    owned_store = None
    if store is None:
        try:
            owned_store = Store.open()
        except (StoreError, OSError, sqlite3.Error) as err:
            raise WriterError(503, 'unavailable', f'engine store unavailable: {err}',
                              detail_code='engine_store_unavailable') from None
        eff_store = owned_store
    else:
        eff_store = store
    eff_room = room if room is not None else Room.over(eff_store)
    try:
        result = oc_seat.dispatch_two_tx(
            store=eff_store,
            room=eff_room,
            engine='claude',
            role='worker',
            program=None,
            socket=None,
            body=validated_user,
            system_prompt=system,
            model=canonical_model,
            requested_model=canonical_model,
            variant=effort,
            row='MGR_TOOL.note_writer',
            close_on_done=1,
            no_auto_resume=True,
            m1_key=f'app:note-writer:{op_id}',
            attested_app_start=(door is not None),
            attested_job_start=attested_job_start,
            app_act='note_writer',
            door=door,
            sealed_writer=True,
            output_tokens=output_tokens,
            cwd=eff_cwd,
            env=env,
            host=host,
            preflight=preflight,
            catalog=catalog,
        )
    except oc_backend.SeatError as err:
        raise _seat_error_to_writer(err) from None
    except (StoreError, OSError, sqlite3.Error) as err:
        raise WriterError(503, 'unavailable', f'engine store error during note writer start: {err}',
                          detail_code='engine_store_unavailable') from None
    finally:
        if owned_store is not None:
            owned_store.close()

    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; the admitted call continues in its own session',
                          detail_code='writer_cancelled_gone')

    wr = result['writer_result']
    raw_model = wr['model']
    confirmed_model = raw_model.removeprefix('anthropic/') if isinstance(raw_model, str) else None
    return AdmittedReply(
        text=wr['text'],
        session=result['session'],
        generation=result['generation'],
        model=confirmed_model,
        account=wr['account'],
        duration_ms=wr['duration_ms'],
        usage=wr['usage'],
    )


# @beacon[
#   id=note-writer@_parse_writer_result,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Recognizes one typed WriterResult in a reply's text (the JSON object whole or trailing after prose): schema_version 1 with a valid note_parts list (kind, authorship_source, text, source_refs). Returns only the typed fields, or None for ordinary prose, so the writer's own text and route evidence stay exactly as they were.,
# ]
def _typed_payload(text):
    """Parse one JSON object from a reply's text: whole text or the last complete object after prose."""
    try:
        return json.loads(text.strip())
    except (ValueError, TypeError, RecursionError):
        pass
    decoder = json.JSONDecoder()
    for index in range(len(text) - 1, -1, -1):
        if text[index] != '{':
            continue
        try:
            parsed, end = decoder.raw_decode(text, index)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict) and not text[end:].strip():
            return parsed
    return None


def _parse_writer_result(text):
    """The typed fields of one WriterResult reply (whole or trailing JSON after prose), or None; never rewrites the reply's own text."""
    try:
        parsed = _typed_payload(text)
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


def _usage(value):
    usage = value if isinstance(value, dict) else {}
    return {key: usage[key] if type(usage.get(key)) is int else None
            for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                        'cache_creation_input_tokens')}


# @beacon[
#   id=opc-pane@note_writer.write,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Validate the shared model/effort/output grammar and single typed user prompt (plain string or semantic text-block list with <=1 cache mark, refusing structured blocks loudly on OpenCode) and use the one admitted Claude start, forwarding operation_id, door and explicitly requested job intent; the default keeps the old optional start callback shape. The explicit OpenCode stateless route, exact prompts, confirmed-or-None model truth, cancellation and WriterError meanings are unchanged.,
# ]
def write(
    system,
    user,
    model,
    effort,
    *,
    gone=None,
    output_tokens=None,
    operation_id=None,
    door=None,
    attested_job_start: bool = False,
    start=None,
    clock=time.monotonic,
):
    """Run on the selected route and return truthful route evidence or a safe WriterError."""
    efforts = model_catalog.canonical_efforts()
    if effort not in efforts:
        raise WriterError(400, 'schema', 'thinking must be one of ' + ', '.join(efforts), detail_code='writer_invalid_request')
    if output_tokens is not None and (type(output_tokens) is not int or not 0 < output_tokens < 2**63):
        raise WriterError(400, 'schema', 'output tokens must be a positive integer',
                          detail_code='writer_invalid_request')
    try:
        model, effort = parse_choice(f'{model}:{effort}')
    except (ValueError, TypeError):
        raise WriterError(400, 'schema', 'model must be a Claude model id or an enabled OpenCode provider/model', detail_code='writer_invalid_request') from None
    if not isinstance(system, str) or not system.strip() or len(system.encode('utf-8')) > SYSTEM_LIMIT or '\0' in system:
        raise WriterError(400, 'schema', 'the system prompt must be text up to 64 KiB', detail_code='writer_invalid_request')
    try:
        validated_user = validate_user(user)
    except ValueError as err:
        raise WriterError(400, 'schema', str(err), detail_code='writer_invalid_request') from None
    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; no call started', detail_code='writer_cancelled_gone')
    if '/' in model:
        if isinstance(validated_user, list):
            raise WriterError(400, 'schema', 'structured cache blocks apply to the Claude route only',
                              detail_code='writer_invalid_request')
        if output_tokens is not None:
            raise WriterError(400, 'schema', 'output tokens apply to the Claude route only',
                              detail_code='writer_invalid_request')
        return _write_opencode(system, validated_user, model, effort, gone=gone, clock=clock)
    started = clock()
    answer = (start or admitted_start)(
        system=system,
        user=validated_user,
        model=model,
        effort=effort,
        output_tokens=output_tokens,
        gone=gone,
        operation_id=operation_id,
        door=door,
        **({'attested_job_start': True} if attested_job_start else {}),
    )
    if not isinstance(answer, AdmittedReply):
        raise WriterError(502, 'cli', 'the admitted Claude start answered no writer reply',
                          detail_code='claude_cli_failed')
    if gone is not None and gone():
        # The rowed session is its own; the page's departure only ends this request's wait.
        raise WriterError(499, 'gone', 'the page went away; the admitted call continues in its own session',
                          detail_code='writer_cancelled_gone')
    text = answer.text if isinstance(answer.text, str) else ''
    if not text.strip():
        raise WriterError(502, 'claude', 'Claude answered with no text', detail_code='claude_empty_text')
    confirmed = answer.model.removeprefix('anthropic/') if isinstance(answer.model, str) else None
    actual_model = confirmed if confirmed is not None and model_catalog.is_valid_claude_max_model(confirmed) else None
    reply = {'text': text, 'model': actual_model, 'effort': effort, 'account': answer.account,
             'seconds': round(clock() - started, 1), 'durationMs': answer.duration_ms,
             'usage': _usage(answer.usage),
             'route': {'backend': 'claude', 'admittedStart': True,
                       'session': answer.session, 'generation': answer.generation}}
    typed = _parse_writer_result(text)
    if typed is not None:  # Additive only: the reply's own text and route evidence stay intact.
        reply.update(typed)
    return reply


# @beacon[
#   id=note-writer@_write_opencode,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=Use public stateless generation on the exact model and effort through backend_for and the real background policy with an explicit Classification; one request with no replay or polling. Typed WriterResult replies retain note_parts beside unchanged text.,
# ]
def _write_opencode(system, user, model, effort, *, gone, clock):
    """One explicitly classified stateless call; no session, agent turn or retry."""
    from background_seat_policy import Classification, check_launch
    from oc_backend import backend_for
    from oc_client import oc_request, parse_model_ref
    import gpt62_launch_guard
    ref = parse_model_ref(model)
    ref['variant'] = effort
    route = backend_for(ref)
    if route != 'opencode':
        raise WriterError(400, 'schema', f'the stateless text stopgap runs only on OpenCode; {model} resolves to {route}',
                          detail_code='writer_invalid_request')
    check_launch(backend=route, own=Classification(launcher='oc_view.sealed'))
    gpt62_launch_guard.check_launch(ref)
    started = clock()
    prompt = system + '\n\n--- User material ---\n\n' + user
    failure = f'OpenCode model {model}#{effort}'
    try:
        code, answer = oc_request('POST', '/api/experimental/generate/text',
                                  {'model': ref, 'prompt': prompt})
    except (OSError, ValueError, RuntimeError) as error:
        raise WriterError(502, 'opencode', f'The OpenCode call for {model}#{effort} could not be read '
                          f'({type(error).__name__}: {error}); server completion is unknown',
                          detail_code='opencode_transport_error') from None
    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; the stateless call has no native cancellation receipt',
                          detail_code='writer_cancelled_gone')
    text = answer.get('text') if isinstance(answer, dict) else None
    if not (code == 200 and isinstance(text, str) and text.strip()):
        reason = failure
        if answer is not None:
            reason += ': ' + json.dumps(answer, ensure_ascii=False)
        raise WriterError(
            502, 'opencode', reason,
            detail_code=('opencode_empty_text' if code == 200 else
                         'opencode_model_not_found' if (code == 404 and isinstance(answer, dict)
                                                        and answer.get('_tag') == 'ModelNotFoundError') else
                         f'opencode_http_{code}'))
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
