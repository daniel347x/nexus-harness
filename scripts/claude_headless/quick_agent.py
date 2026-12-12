"""Launch-local native manager-quick, composed from the ONE declarative quick-worker doctrine."""
import hashlib
from pathlib import Path

import model_catalog
import prompt_composer

SOURCE = Path(__file__).resolve().parents[2] / 'agents' / 'prompts' / 'quick_worker_doctrine.md'


# @beacon[
#   id=claude-headless@manager_quick_definition,
#   slice_labels=opc-basic,opc-manager,opc-claude-host-sessions,opc-agents-prompts,
#   kind=ast,
#   comment=Generates launch-local native manager-quick plus its effort variants read from model_catalog.manager_quick_efforts() by composing the declarative claude_manager_quick profile (Manager preamble plus the quick-worker doctrine, every slot kept default); inherited model and MCP tools, no native grandchildren.,
# ]
def manager_quick_definition() -> tuple[dict, dict]:
    raw = SOURCE.read_bytes()
    body = raw.decode('utf-8')
    if not body.strip():
        raise ValueError('quick-worker doctrine is empty; Manager launch refused')
    composed = prompt_composer.compose(
        'claude_manager_quick', strict=False,
        source_overrides={'quick_worker_doctrine': Path(SOURCE)})
    # Omit tools deliberately: a built-in-only list would cut off Workflowy MCP.
    base = {
        'description': 'Manager-controlled quick work on a socket; read its prompt and write ## Result. Use this agent, never general-purpose, for real quick work. Thinking effort: the session default.',
        'prompt': composed['text'],
        'model': 'inherit',
        # No native grandchildren, and the Manager's SendMessage (its own steering of these children)
        # stays the Manager's; MCP inheritance remains intact.
        'disallowedTools': ['Agent', 'SendMessage'],
    }
    levels = model_catalog.manager_quick_efforts()
    definition = {'manager-quick': base}
    for level in levels:
        definition['manager-quick-' + level] = {**base, 'effort': level,
            'description': base['description'].replace('Thinking effort: the session default.',
                                                       f'Thinking effort: {level}.')}
    return definition, {'source_path': str(SOURCE),
        'source_sha256': hashlib.sha256(raw).hexdigest(), 'model': 'inherit',
        'effort_variants': ['manager-quick-' + level for level in levels],
        'tools': 'inherited shell/file and MCP; Agent and SendMessage excluded'}
