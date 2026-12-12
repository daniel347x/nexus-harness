"""Shared Manager doctrine composed declaratively for the native hosts.

The Manager's doctrine is ``agents/prompts/manager.md`` — the frontmatter-free body shared with the
catalog-rendered OpenCode primary agent. The persistent headless host needs the same doctrine as a
plain prompt body for Claude Code, adapted for the native harness; the native Antigravity host needs
the same body as a ``systemPrompt.append`` overlay:

- Claude Code (:func:`compose_manager_prompt`): the manifest's ``claude_manager`` profile — the
  doctrine with its OpenCode-only mechanics replaced by native fragments, the native runtime section
  and the shared native context overlay appended;
- Antigravity (:func:`compose_agy_manager_prompt`): the manifest's ``agy_manager`` profile — the
  coding-persona override preamble, the same doctrine with its Antigravity-native fragments, the
  native Manager runtime and the context binding.

Every byte is declared in ``config/prompt_slots.toml`` and the slot-marked documents under
``agents/prompts/``; this module holds no English adaptation anchor. Composition never stops a
launch and is never silent: a faulted slot keeps its source text and returns a loud
``PROMPT SLOT DRIFT`` warning (stderr and the launch record), while ``strict=True`` raises the
    typed :class:`prompt_composer.PromptSlotError` for slot faults. This module performs no inference and never talks
to the host. The composer is read-only; the separate publication helper atomically writes an
owner-readable latest-prompt preview.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile

import prompt_composer

MANAGER_PATH = Path(__file__).resolve().parents[2] / "agents" / "prompts" / "manager.md"
"""The frontmatter-free Manager doctrine source shared with the catalog renderer."""


def latest_prompt_path() -> Path:
    return Path.home() / '.local/state/opencode-companion/claude-headless/manager-prompt-latest.md'


# @beacon[
#   id=opc@publish_manager_prompt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Atomically publishes the exact prepared or launched Manager prompt at a stable owner-readable state path; never edits Claude settings.,
# ]
def publish_manager_prompt(text: str, path: Path | None = None) -> str:
    """Publish a complete UTF-8 prompt atomically, without following an existing target symlink."""
    path = latest_prompt_path() if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.manager-prompt-', delete=False) as out:
            temporary = Path(out.name)
            out.write(text.encode('utf-8'))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return str(path)


# @beacon[
#   id=opc@compose_manager_prompt,
#   slice_labels=opc-basic,opc-manager,opc-runtime-code,opc-agents-prompts,
#   kind=ast,
#   comment=Composes the native Manager prompt through the declarative claude_manager profile (manager.md's slots, the Claude native runtime overlay and the context binding) with startup-pinned MANAGER_PATH or an explicit source; empty doctrine raises ValueError, live slot drift stays loud and non-blocking, strict raises PromptSlotError, and the quick-doctrine preflight still runs before a launch.,
# ]
def compose_manager_prompt(*, strict: bool = False, source: Path | None = None) -> dict:
    """Compose the body-only native Manager prompt; doctrine drift warns loudly, never refuses.

    Reads :data:`MANAGER_PATH` (or ``source``) through the declarative ``claude_manager`` profile: the
    doctrine's declared slots are replaced with their Claude-native fragments, the native runtime
    section and the shared native context overlay are appended.

    Returns the composition record plus ``source_path``, ``source_sha256`` and ``manager_quick``:
    the composed system prompt as text, the doctrine file's path and byte SHA-256, the manifest's
    ``kind`` / ``profile`` / ``runtime`` / ``doctrine_source`` / ``sources`` / ``slots_applied`` /
    ``overrides`` / ``prompt_sha256`` / ``bytes`` / ``warnings`` / ``drifted`` / ``drift``, and the
    quick-agent preflight provenance. Raises ``ValueError`` for an empty doctrine (strict mode also
    raises :class:`prompt_composer.PromptSlotError` on a slot fault or ``PromptCompositionError`` on residual
    OpenCode-only text); it never writes, launches or infers anything. The quick-doctrine preflight runs before a
    launch is composed, so a missing or invalid quick doctrine still refuses before host contact.
    """
    path = Path(source) if source is not None else MANAGER_PATH
    raw_bytes = path.read_bytes()
    body = raw_bytes.decode("utf-8")
    if not body.strip():
        raise ValueError(f'the Manager source is empty: {path}')
    composed = prompt_composer.compose(
        'claude_manager', strict=strict, source_overrides={'manager': path})
    # Restart's mandatory composition preflight catches a missing/invalid quick doctrine
    # BEFORE contacting or closing the host. The actual launch regenerates its snapshot.
    from .quick_agent import manager_quick_definition
    _, quick_provenance = manager_quick_definition()
    return {
        **composed,
        "source_path": str(path),
        "source_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "manager_quick": quick_provenance,
    }


# @beacon[
#   id=opc-manager@compose_agy_manager_prompt,
#   slice_labels=opc-manager,opc-claude-seats,opc-runtime-code,opc-agents-prompts,
#   kind=ast,
#   comment=Composes manager.md for the native Antigravity systemPrompt.append through the declarative agy_manager profile: persona-override preamble, Antigravity-native slot fragments, native Manager runtime and the context binding; empty doctrine raises ValueError and strict raises PromptSlotError while live drift stays loud and non-blocking.,
# ]
def compose_agy_manager_prompt(*, strict: bool = False, source: Path | None = None) -> dict:
    """Return the native Manager overlay and source hashes; no launch, account change or global install."""
    path = Path(source) if source is not None else MANAGER_PATH
    raw = path.read_bytes()
    body = raw.decode('utf-8')
    if not body.strip():
        raise ValueError(f'the Manager source is empty: {path}')
    composed = prompt_composer.compose(
        'agy_manager', strict=strict, source_overrides={'manager': path})
    return {
        **composed,
        'source_path': str(path),
        'source_sha256': hashlib.sha256(raw).hexdigest(),
    }
