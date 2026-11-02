"""Host-owned Workflowy invocation identity; native permission input stays lexical JSON."""
import json
import urllib.error
import urllib.request
import uuid

from .lexical import parse_record

INVOCATION_META = 'workflowy-nexus/invocation'
WORKFLOWY_PREFIX = 'mcp__workflowy__'


def workflowy_tool(name):
    return isinstance(name, str) and name.startswith(WORKFLOWY_PREFIX)


def _replace_member(text, name, replacement):
    """Replace one value, or append a member, without rewriting any other JSON token."""
    _, root = parse_record(text.encode('utf-8'))
    fields = root.members()
    value = fields.get(name)
    if value is not None:
        return text[:value.start] + replacement + text[value.end:]
    closing = root.end - 1
    member = (',' if fields else '') + json.dumps(name) + ':' + replacement
    return text[:closing] + member + text[closing:]


# @beacon[
#   id=opc@splice_workflowy_invocation,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Splices the host invocation carrier into object or JSON-string params while preserving every other lexical value including wide integers and numeric exponents.,
# ]
def splice_workflowy_invocation(input_raw, invocation_id, intent):
    """Only the reserved member is new; numbers never pass through float serialization."""
    _, root = parse_record(input_raw.encode('utf-8'))
    params = root.members().get('params')
    carrier = json.dumps({'protocol': 1, 'invocation_id': invocation_id, 'intent': intent},
                         separators=(',', ':'))
    if params is None or params.kind == 'null':
        replacement = '{"_nexus":' + carrier + '}'
    elif params.kind == 'object':
        replacement = _replace_member(input_raw[params.start:params.end], '_nexus', carrier)
    elif params.kind == 'string':
        replacement = json.dumps(_replace_member(params.scalar, '_nexus', carrier), ensure_ascii=False)
    else:
        return input_raw  # Invalid product input is the daemon's validation error, not a host refusal.
    return _replace_member(input_raw, 'params', replacement)


def _response_json(response):
    text = response.read().decode('utf-8')
    if 'text/event-stream' in response.headers.get('Content-Type', ''):
        for event in text.replace('\r\n', '\n').replace('\r', '\n').split('\n\n'):
            data = '\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith('data:'))
            if data:
                value = json.loads(data)
                if isinstance(value, dict) and 'id' in value:
                    return value
        raise ValueError('initialize stream has no JSON-RPC response')
    return json.loads(text)


# @beacon[
#   id=opc@probe_workflowy_invocation,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Probes initialize over JSON or SSE on the generation's exact endpoint for invocation capability; closes its own probe session and never dispatches a tool or borrows a native session.,
# ]
def probe_workflowy_invocation(url, bearer=None):
    """Run off-loop. The maintained one-hour transport budget is unchanged; no model turn."""
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
    if bearer:
        headers['Authorization'] = 'Bearer ' + bearer
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-03-26', 'capabilities': {},
        'clientInfo': {'name': 'claude-host-capability', 'version': '1'}}}
    with urllib.request.urlopen(urllib.request.Request(url, json.dumps(payload).encode(), headers),
                                timeout=3600) as response:
        session_id = response.headers.get('Mcp-Session-Id')
        result = _response_json(response).get('result') or {}
    if session_id:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**headers,
                    'Mcp-Session-Id': session_id, 'MCP-Protocol-Version': result.get('protocolVersion', '2025-03-26')},
                    method='DELETE'), timeout=3600):
                pass
        except (urllib.error.URLError, OSError):
            pass  # Only our idle probe session; cleanup cannot change capability evidence.
    meta = result.get('_meta') or {}
    return {'protocol': 1 if (meta.get(INVOCATION_META) or {}).get('protocol') == 1 else None,
            'instance_id': (meta.get('workflowy-nexus/daemon') or {}).get('instance_id')}


def _json_bodies(value):
    """Native model-facing text and structured tool results, not guessed prose error codes."""
    if isinstance(value, dict):
        yield value
        for key in ('structuredContent', 'content', 'tool_use_result'):
            if key in value:
                yield from _json_bodies(value[key])
        if value.get('type') == 'text':
            yield from _json_bodies(value.get('text'))
    elif isinstance(value, list):
        for item in value:
            yield from _json_bodies(item)
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return
        if isinstance(parsed, (dict, list)):
            yield from _json_bodies(parsed)


# @beacon[
#   id=opc@call_outcome,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Classifies typed daemon outcomes before native error flags; opaque failed results remain ambiguous while completed receipts and typed unknown/conflict answers resolve the key without altering model-facing content.,
# ]
def call_outcome(block, diagnostic=None):
    """The daemon's typed outcomes take precedence over native generic transport errors."""
    failed = bool(block.get('is_error'))
    for body in _json_bodies([block, diagnostic]):
        failed = failed or bool(body.get('isError') or body.get('is_error'))
        receipt = (body.get('_meta') or {}).get(INVOCATION_META) or {}
        if receipt.get('state') == 'completed':
            return 'resolved', None
        error = body.get('error')
        if not isinstance(error, dict):
            continue
        code = error.get('code')
        if code in ('upstream_outcome_unknown', 'invocation_key_conflict'):
            return 'resolved', error
        if code == 'restarting' and error.get('outcome') == 'not_sent':
            return 'not_sent', error
        if code == 'forbidden_parameter' and '_nexus' in str(error):
            return 'legacy', error
        # A typed product validation/operation error IS a conclusive reply, not a lost stream.
        if code:
            return 'resolved', error
    return ('ambiguous', None) if failed else ('resolved', None)


# @beacon[
#   id=opc@WorkflowyInvocations,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Binds tool-use IDs to fresh keys and cached decisions; unresolved identical reissues recover the same key and conclusive answers end adoption; a refused or unavailable recovery never becomes fresh unkeyed execution.,
# ]
class WorkflowyInvocations:
    """One generation's calls. Durable permission rows retain keys beside their exact answers."""

    def __init__(self):
        self.calls = {}
        self.capability = {}

    # @beacon[
    #   id=opc@WorkflowyInvocations.restore,
    #   slice_labels=opc-claude-seats,opc-claude-restart,
    #   kind=ast,
    #   comment=Rebuilds an adopted generation's calls from immutable permission rows and committed outcome events, signature back to a tuple and adoption derived from a repeated key, so an unresolved identical reissue recovers the same key and never becomes a fresh or unkeyed write.,
    # ]
    def restore(self, rows, outcomes):
        """An adopted generation's calls, from what was committed. ``rows`` are its permission bodies in request
        order, ``outcomes`` its workflowy_invocation_outcome details in event order. JSON gives ``signature`` back as
        a list and prepare() compares tuples: left a list, an unresolved reissue would silently mint a fresh key."""
        for body in rows:
            row = body.get('workflowy_invocation')
            if row:
                row = {**row, 'signature': tuple(row['signature'])}
                self.calls[(row['signature'][0], row['tool_use_id'])] = row
        for outcome in outcomes:
            for row in self.calls.values():
                if (row['tool_use_id'], row['invocation_id']) == (outcome.get('tool_use_id'), outcome.get('invocation_id')):
                    row['state'] = outcome['state']
                    if outcome.get('retry_after'):
                        row['retry_after'] = outcome['retry_after']
        # prepare() marks the older row when a reissue takes its key; the row itself was immutable by then.
        newest = {}
        for row in self.calls.values():
            if row['invocation_id'] in newest:
                newest[row['invocation_id']]['state'] = 'adopted'
            newest[row['invocation_id']] = row

    def prepare(self, request, input_raw):
        tool_id = request.get('tool_use_id')
        if not isinstance(tool_id, str):
            tool_id = 'request:' + str(request.get('request_id'))
        identity = (request.get('agent_id'), tool_id)
        existing = self.calls.get(identity)
        if existing is not None:
            return existing
        signature = (request.get('agent_id'), request.get('tool_name'), input_raw)
        adopt = next((row for row in self.calls.values() if row['signature'] == signature
                      and row['state'] in ('ambiguous', 'not_sent', 'legacy')), None)
        row = {'invocation_id': adopt['invocation_id'] if adopt else 'nxi1-' + str(uuid.uuid4()),
               'intent': 'recover' if adopt and adopt['state'] == 'ambiguous' else 'invoke',
               'signature': signature, 'state': 'pending', 'input_raw': input_raw,
               'tool_use_id': tool_id, 'keyed': False}
        if adopt:
            row['retry_after'] = adopt.get('retry_after', 0)
            row['unkeyed_fallback'] = adopt['state'] == 'legacy'
            adopt['state'] = 'adopted'
        self.calls[identity] = row
        return row

    def input(self, row, capability):
        """None means recovery cannot be sent here; it must become the typed unknown outcome."""
        row['keyed'] = capability.get('protocol') == 1 and not row.get('unkeyed_fallback')
        if row['keyed']:
            try:
                return splice_workflowy_invocation(row['input_raw'], row['invocation_id'], row['intent'])
            except (ValueError, TypeError):
                row['keyed'] = False  # Invalid original input still gets the daemon's existing validation.
        return None if row['intent'] == 'recover' else row['input_raw']

    def observe(self, block, diagnostic=None):
        tool_id = block.get('tool_use_id')
        for row in self.calls.values():
            if row['tool_use_id'] != tool_id or row['state'] not in ('pending', 'ambiguous', 'not_sent'):
                continue
            state, error = call_outcome(block, diagnostic)
            # Refusing a lookup says nothing about the ORIGINAL possibly executed invocation.
            # A recover request can never become invoke, including after rollback/session refusal.
            row['state'] = ('ambiguous' if row['intent'] == 'recover' and state in ('not_sent', 'legacy') else state)
            if state == 'not_sent':
                delay = (error or {}).get('retry_after', 0)
                row['retry_after'] = delay if type(delay) in (int, float) and delay > 0 else 0
            if state == 'legacy':
                self.capability = {}  # This daemon refused before dispatch; next attempt is unkeyed.
            return row
        return None
