"""The shared one-shot writer (POST /api/note-writer).

The Edit Note window builds the prompt (its words live in static/refine-defaults.js, beside the
other Refine prompts) and posts it here; this module answers the model's text or a plain error.

The Claude route is one ordinary admitted start through U2-P5: a rowed Claude session whose first
deadline is written in the row's own transaction, its first input ending with ``--close``, keyed
by the press's ``operationId`` (design rev 26 §3.15). It is reached only through the injectable
``admitted_start`` seam, which receives the exact ``system`` and ``user`` strings and the optional
``output_tokens`` the page asked for (``CLAUDE_CODE_MAX_OUTPUT_TOKENS`` is the U2-P5 owner's to set).
The U2-P5 one-shot start and its ``output_tokens`` forwarding are not built at this base (Wave 18
Units 2 and 3), so the default seam refuses by name instead of an unrowed ``claude -p`` child or a
second transport.

The OpenCode route is one stateless ``POST /api/experimental/generate/text`` through RB-3
``backend_for`` and ``background_seat_policy``, failing loudly: it has no session, no tools, no
usage receipt and no native cancellation receipt.

Nothing here runs a child of its own, sleeps, polls, waits out a deadline, captures an account or
guesses a configuration directory.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
import time

import model_catalog  # the one models catalog: no model or effort list lives here

SYSTEM_LIMIT = 64 * 1024    # UTF-8 bytes; the system prompt is one argv string (Linux caps one at 128 KiB)
BODY_LIMIT = 8 * 1024 * 1024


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


# @beacon[
#   id=opc-pane@note_writer.admitted_start,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=The writer's one Claude seam: an injectable admitted start that receives the exact system and user strings, the canonical model and effort, the optional output_tokens and the page's gone check, and answers an AdmittedReply. Its default refuses by name because U2-P5's rowed one-shot start and its output_tokens forwarding are not built at this base; no unrowed claude -p child or second transport exists.,
# ]
def admitted_start(*, system, user, model, effort, output_tokens=None, gone=None):
    """Start one rowed Claude session through U2-P5 and return its own answer.

    U2-P5's start writes the session row and its first deadline in the row's own transaction and
    takes the press's ``operationId``; the first input ends with ``--close`` so the session ends
    itself when the note is written. That start entry, and its forwarding of ``output_tokens`` to
    ``CLAUDE_CODE_MAX_OUTPUT_TOKENS``, are Wave 18 Units 2 and 3 and are absent here: the writer
    refuses by name rather than resurrecting an unrowed ``claude -p`` print child.
    """
    raise WriterError(
        503, 'unavailable',
        'the admitted Claude start for the note writer (a rowed U2-P5 session whose first input ends with --close) '
        'is not built yet; no note was written',
        detail_code='writer_start_unavailable')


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
#   comment=Validates efforts, the optional positive-int output_tokens (a signed 64-bit integer) and the Claude reply model ids through the shared models catalog, then dispatches through the injectable admitted Claude start or the OpenCode stateless text route. Preserve the exact system and user strings, the page's gone cancellation and plain WriterError failures; never substitute a tool-enabled turn, a child process or a second transport.,
# ]
def write(system, user, model, effort, *, gone=None, output_tokens=None, start=None, clock=time.monotonic):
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
    if not isinstance(user, str) or not user.strip():
        raise WriterError(400, 'schema', 'the prompt is empty', detail_code='writer_invalid_request')
    if gone is not None and gone():
        raise WriterError(499, 'gone', 'the page went away; no call started', detail_code='writer_cancelled_gone')
    if '/' in model:
        if output_tokens is not None:
            raise WriterError(400, 'schema', 'output tokens apply to the Claude route only',
                              detail_code='writer_invalid_request')
        return _write_opencode(system, user, model, effort, gone=gone, clock=clock)
    started = clock()
    answer = (start or admitted_start)(system=system, user=user, model=model, effort=effort,
                                       output_tokens=output_tokens, gone=gone)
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
    actual_model = answer.model if isinstance(answer.model, str) and model_catalog.is_valid_claude_max_model(answer.model) else model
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
#   comment=Use public stateless generation on the exact model and effort through RB-3 backend_for and background_seat_policy; one request, no replay, no catalog poll, no deadline and no configuration-directory guess. Every refusal carries a closed detail_code while a typed WriterResult reply keeps its note_parts beside the unchanged text.,
# ]
def _write_opencode(system, user, model, effort, *, gone, clock):
    """One stateless call; no session, no agent turn, no retry."""
    from background_seat_policy import check_launch
    from oc_backend import backend_for
    from oc_client import oc_request, parse_model_ref
    import gpt62_launch_guard
    ref = parse_model_ref(model)
    ref['variant'] = effort
    route = backend_for(ref)
    if route != 'opencode':
        raise WriterError(400, 'schema', f'the stateless text stopgap runs only on OpenCode; {model} resolves to {route}',
                          detail_code='writer_invalid_request')
    check_launch(model=ref, launcher='oc_view.sealed')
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
