"""Pure native readback parsing and model/effort comparison.

The host owns per-act requests and their replies. This module keeps no session
state, operation journal, Send gate or background work.
"""
from __future__ import annotations

import re

import native_surface

SETTING_METHODS = ('apply_flag_settings', 'apply_effort')
CONTROL_METHODS = tuple(sorted(set(native_surface.names('claude', 'control')) & {
    *SETTING_METHODS, 'get_settings', 'interrupt', 'mcp_reconnect', 'mcp_status', 'stop_task',
}))
MODEL_ALIASES = ('haiku', 'sonnet', 'opus', 'fable')
_DATED = re.compile(r'(.+?)[-@](\d{8})')


def _undated(model):
    match = _DATED.fullmatch(model)
    return match.group(1) if match else model


def compare_model(requested, applied):
    """Return match, differs or unknown against the native applied model.

    Equal names, release-date suffixes and documented family aliases match.
    Missing or less-specific applied values are unknown, never a remap.
    """
    if not isinstance(requested, str) or not requested.strip():
        return 'unknown'
    if not isinstance(applied, str) or not applied.strip():
        return 'unknown'
    requested, applied = requested.strip().lower(), applied.strip().lower()
    if requested == applied or _undated(requested) == _undated(applied):
        return 'match'
    tokens = [token for token in re.split(r'[^a-z0-9]+', applied) if token]
    if requested in MODEL_ALIASES:
        return 'match' if tokens and tokens[0] in (requested, 'claude') and requested in tokens else 'differs'
    if applied in MODEL_ALIASES:
        family = [token for token in re.split(r'[^a-z0-9]+', requested) if token]
        return 'unknown' if applied in family else 'differs'
    return 'differs'


def compare_effort(requested, applied):
    """Equal levels match; another known level differs; an unrecognized value is unknown."""
    from .launch import EFFORT_LEVELS
    if not isinstance(requested, str) or not requested.strip():
        return 'unknown'
    if not isinstance(applied, str) or not applied.strip():
        return 'unknown'
    requested, applied = requested.strip().lower(), applied.strip().lower()
    if requested == applied:
        return 'match'
    return 'differs' if applied in EFFORT_LEVELS else 'unknown'


def model_matches(requested, applied):
    """Whether the native applied model verifies the requested model."""
    return compare_model(requested, applied) == 'match'


def effort_matches(requested, applied):
    """Whether the native applied effort verifies the requested effort."""
    return compare_effort(requested, applied) == 'match'


def parse_readback(record):
    """Extract only applied.model and applied.effort from a successful native reply.

    Effective-only or incomplete replies leave the missing values unknown. This
    parser does not settle an operation or decide whether a session may Send.
    """
    if not isinstance(record, dict) or record.get('status') != 'success':
        return None
    response = record.get('response') if isinstance(record.get('response'), dict) else {}
    body = response.get('response') if isinstance(response.get('response'), dict) else {}
    applied = body.get('applied') if isinstance(body.get('applied'), dict) else {}
    effective = body.get('effective') if isinstance(body.get('effective'), dict) else {}
    model, effort = applied.get('model'), applied.get('effort')
    model = model if isinstance(model, str) and model else None
    effort = effort if isinstance(effort, str) and effort else None
    return {'model': model, 'effort': effort, 'applied': applied, 'effective': effective,
            'complete': model is not None and effort is not None}


def workflowy_status(record):
    """A connected status alone is not a catalog; require the native process's actual tools."""
    body = ((record or {}).get('response') or {}).get('response') or {}
    servers = body.get('mcpServers')
    server = next((row for row in servers if isinstance(row, dict) and row.get('name') == 'workflowy'), None
                  ) if isinstance(servers, list) else None
    tools = server.get('tools') if server else None
    actual_tools = (isinstance(tools, list) and any(isinstance(tool, dict) and isinstance(tool.get('name'), str)
                                                 and tool['name'] for tool in tools))
    return server, bool(server and server.get('status') == 'connected' and actual_tools)


def initialize_route_ready(record):
    """Interpret native readiness without rewriting the owner or asserting a missing Max plan."""
    from .accounts import ANNUAL_OAUTH

    if (record.get('credential_binding') or {}).get('mode') == ANNUAL_OAUTH:
        return (record.get('annual_initialize') or {}).get('accepted') is True
    return bool(record.get('initialize_max_confirmed'))
