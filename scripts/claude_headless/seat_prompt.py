"""System prompts for Claude Code seats and the Antigravity Conductor, composed declaratively.

Every public composer here is a thin, read-only caller of :mod:`prompt_composer`. The slot-marked
documents under ``agents/prompts/``, the declared overlays and fragments in
``config/prompt_slots.toml`` own every byte; no English sentence in this module is an adaptation
anchor:

- **quick worker / quick helper** (:func:`compose_quick_worker_prompt`): the ``claude_quick_worker``
  profile — the top-level preamble, the quick-worker agent body, the quick-worker doctrine with its
  six native-mechanics slots replaced, the native seat runtime and the native context binding;
- **dispatched worker or fresh lead seat** (:func:`compose_cast_worker_prompt`, ``oc_seat
  dispatch``): the ``claude_cast_worker`` profile, the worker doctrine kept whole (workers read it
  as written with slot markers stripped; the worker-only cut is the Conductor's alone);
- **Claude Conductor** (:func:`compose_conductor_prompt`, U2a, for ``oc_launch``): the
  ``claude_conductor`` profile — the ``conductor`` body, the worker doctrine with its
  ``worker_only_*`` spans omitted, the native CONDUCTOR runtime and the binding. Role policy
  ``replace``: Claude Code's own coding prompt is dropped, so this prompt stands on its own;
- **Antigravity Conductor** (:func:`compose_agy_conductor_prompt`, for ``oc_launch`` with an
  ``antigravity/*`` model): the ``agy_conductor`` profile, the same doctrine family adapted for
  native Antigravity tools and ``systemPrompt.append`` (explicitly overriding Antigravity's built-in
  coding persona by instruction; no ``replace`` mode).

Composition is deterministic, as in :mod:`claude_headless.manager`. Strict mode raises
:class:`prompt_composer.PromptSlotError` on a slot fault or ``PromptCompositionError`` on residual
OpenCode-only text. Live composition (``strict=False``) never stops a launch: a faulted slot keeps the text whose span is in
doubt, every other declared slot still applies, and a loud ``PROMPT SLOT DRIFT`` warning is
returned (stderr and the seat's ``prompt_drift`` label). :func:`drift_label` names the faulted slots
for that label. ``source`` / ``agent_source`` substitute one declared document (tests) without
editing the manifest. The seat's own ``cc-…`` id is NOT in the system prompt: it arrives in the
first message (a Conductor's is bound into its registry row), so every session of one kind and agent
shares one system prompt; provider cache reuse is a separate observed outcome, not a composition guarantee.
Nothing here talks to the host.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import agent_catalog
import prompt_composer


def _stable_entry(relative_path: str) -> str:
    try:
        import published_source
    except ModuleNotFoundError:
        scripts_dir = str(Path(__file__).resolve().parents[1])
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import published_source
    return str(published_source.stable_entry(relative_path, origin=__file__))


REPO = Path(__file__).resolve().parents[2]
CAST_SOURCE = REPO / 'agents' / 'prompts' / 'worker_doctrine.md'
QUICK_SOURCE = REPO / 'agents' / 'prompts' / 'quick_worker_doctrine.md'
OC_SCRIPTS = _stable_entry('scripts')
OC_SEAT = _stable_entry('scripts/oc_seat.sh')
"""The canonical stable seat-script path used by declared prompt sources."""
CONDUCTOR_AGENT = 'conductor'

SEPARATOR = '\n\n---\n\n'


def _doctrine_text(path: Path, what: str) -> str:
    """Read one doctrine document and refuse an empty one: there is nothing to compose."""
    text = Path(path).read_bytes().decode('utf-8')
    if not text.strip():
        raise ValueError(f'{what} doctrine {path} is empty; refusing to compose a seat prompt')
    return text


def _validate_agent(agent: str) -> None:
    """Refuse a bad or unregistered agent name, exactly as the catalog reader would."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', agent or ''):
        raise ValueError(f'{agent!r} is not an agent name')
    try:
        agent_catalog.require_agent(agent)
    except agent_catalog.UnknownAgentError as error:
        raise ValueError(f'unregistered agent {agent!r} in config/agents.toml') from error


def drift_label(composed: dict) -> str | None:
    """The seat label naming the slots a doctrine drift left with their source text (None when nothing drifted),
    so `oc_seat info` shows it beside the seat for as long as the seat lives."""
    drifted = composed.get('drifted') or []
    return ', '.join(drifted)[:2000] if drifted else None


# @beacon[
#   id=seat-prompt@compose_quick_worker_prompt,
#   slice_labels=opc-claude-seats,opc-runtime-code,opc-agents-prompts,
#   kind=ast,
#   comment=Composes fresh Claude quick-worker prompts through the declarative claude_quick_worker profile: preamble, catalog agent body, slot-marked quick-worker doctrine with its six native mechanics fragments, native seat runtime and context binding; validates the agent name and a non-empty doctrine, returning composer metadata and non-blocking drift (strict raises PromptSlotError).,
# ]
def compose_quick_worker_prompt(agent: str, *, strict: bool = False, source: Path | None = None) -> dict:
    """The system prompt appended to Claude Code's own for one quick worker or helper.

    Returns the :func:`prompt_composer.compose` record (``text``, ``kind``, ``profile``, ``runtime``,
    ``agent``, ``doctrine_source``, ``sources``, ``slots_applied``, ``overrides``, ``prompt_sha256``,
    ``bytes``, ``warnings``, ``drifted``, ``drift``). ``source`` substitutes the quick-worker doctrine
    document (tests). Raises ``ValueError`` for a bad or unregistered agent name or an empty doctrine
    (strict mode additionally raises :class:`prompt_composer.PromptSlotError` on any slot fault or
     ``PromptCompositionError`` on residual OpenCode-only text). Workers and helpers share it:
     the first message says which one."""
    _validate_agent(agent)
    path = Path(source) if source is not None else QUICK_SOURCE
    _doctrine_text(path, 'quick-worker')
    return prompt_composer.compose(
        'claude_quick_worker', agent=agent, strict=strict,
        source_overrides={'quick_worker_doctrine': path} if source is not None else None)


# @beacon[
#   id=seat-prompt@compose_cast_worker_prompt,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=The Claude system prompt of a fresh seat (oc_seat dispatch: an ordinary program worker or a fresh lead seat) composed through claude_cast_worker: top-level preamble, cast agent body, whole worker doctrine, native cast runtime and context binding; distinguishes OpenCode's loaded agent system body from separate discovered/configured instructions and effective loading, validates the agent name and non-empty doctrine, and returns composer metadata and non-blocking drift.,
# ]
def compose_cast_worker_prompt(agent: str, *, strict: bool = False, source: Path | None = None) -> dict:
    """The system prompt appended to Claude Code's own for a dispatched cast worker or a fresh lead seat
    (``oc_seat dispatch``), composed through ``claude_cast_worker``. OpenCode uses a loaded nonempty agent system body
    instead of its default coding system text, with discovered/configured instructions selected separately by Location
    and discovery settings; source composition does not certify effective instruction loading.
    Workers and lead seats share it: the first message says which. The doctrine keeps its worker-only spans with all slot markers stripped:
    the cut is the Conductor's alone. Same record and refusals as :func:`compose_quick_worker_prompt`."""
    _validate_agent(agent)
    path = Path(source) if source is not None else CAST_SOURCE
    _doctrine_text(path, 'worker')
    return prompt_composer.compose(
        'claude_cast_worker', agent=agent, strict=strict,
        source_overrides={'worker_doctrine': path} if source is not None else None)


# @beacon[
#   id=seat-prompt@compose_conductor_prompt,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=The Claude Conductor system prompt (role policy replace) composed through the declarative claude_conductor profile: preamble, conductor body, worker doctrine with worker-only spans omitted, native CONDUCTOR runtime and context binding; OpenCode's loaded agent system body and separate discovered/configured instructions are not an effective-loading receipt. source/agent_source substitute the dominant documents for tests while live drift stays loud and non-blocking.,
# ]
def compose_conductor_prompt(*, strict: bool = False, source: Path | None = None,
                             agent_source: Path | None = None) -> dict:
    """The whole system prompt of a Claude Code Conductor (``oc_launch``; role ``conductor``, policy ``replace``).
    OpenCode uses a loaded nonempty agent system body instead of its default coding system text, with
    discovered/configured instructions selected separately by Location and discovery settings; source composition
    does not certify effective instruction loading. Composition is the manifest's ``claude_conductor`` profile:
    the request's worker-only slots are omitted and the wait/context passages defer to the runtime section. Same record and refusals as
    :func:`compose_quick_worker_prompt`; ``source`` / ``agent_source`` substitute the two doctrine documents (tests).
    The Conductor's own id is never in it: it is bound into the registry."""
    overrides = {}
    if source is not None:
        _doctrine_text(Path(source), 'worker')
        overrides['worker_doctrine'] = Path(source)
    if agent_source is not None:
        overrides['conductor'] = Path(agent_source)
    return prompt_composer.compose(
        'claude_conductor', strict=strict, source_overrides=overrides or None)


# @beacon[
#   id=seat-prompt@compose_agy_conductor_prompt,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=The native Antigravity Conductor systemPrompt.append overlay composed through the declarative agy_conductor profile: coding-persona override preamble, conductor body, the worker doctrine with its worker-only spans omitted and Antigravity-native mechanics, and the CONDUCTOR runtime; returns composer metadata including doctrine_source for antigravity.Runtime.launch.,
# ]
def compose_agy_conductor_prompt(*, strict: bool = False, source: Path | None = None,
                                 agent_source: Path | None = None) -> dict:
    """The ``systemPrompt.append`` overlay of a native Antigravity Conductor (``oc_launch``; host ``role: worker``,
    labels ``standing_role: conductor`` + ``result_required: 'false'``, never reusing ``kind``).

    The manifest's ``agy_conductor`` profile composes the one ``conductor`` body and the one worker doctrine (its
    marked worker-only spans omitted, its Antigravity-native fragments applied), the dispatch/message doctrine and the
    Conductor runtime, so one doctrine serves both Claude Code and Antigravity. Because Antigravity exposes only
    ``systemPrompt.append`` (no replace mode), the preamble explicitly overrides the built-in coding persona by
    instruction. Returns the same composition shape as :func:`compose_conductor_prompt` plus ``doctrine_source`` for
    ``antigravity.Runtime.launch``."""
    overrides = {}
    if source is not None:
        _doctrine_text(Path(source), 'Antigravity worker')
        overrides['worker_doctrine'] = Path(source)
    if agent_source is not None:
        overrides['conductor'] = Path(agent_source)
    return prompt_composer.compose(
        'agy_conductor', strict=strict, source_overrides=overrides or None)


def agent_body(agent: str) -> tuple[str, str, Path]:
    """Return the catalog's frontmatter-free body, source SHA-256 and source path."""
    _validate_agent(agent)
    body, sha256, path = agent_catalog.agent_body_text(agent)
    return body.strip(), sha256, path
