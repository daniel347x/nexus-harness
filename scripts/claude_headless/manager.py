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

MANAGER_CWD = "/mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions"
"""The Manager sessions folder: a native Claude Manager's working directory."""

OPENCODE_MANAGER_AGENT = "manager"
"""The catalog's OpenCode primary Manager agent (``config/agents.toml``)."""

OPENCODE_MANAGER_GPT_AGENT = "manager-gpt"
"""The catalog's OpenCode Manager agent for GPT models (the same doctrine with a GPT overlay)."""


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
#   comment=Composes the native Manager prompt through the declarative claude_manager profile (manager.md's slots, the Claude native runtime overlay and the context binding) with startup-pinned MANAGER_PATH or an explicit source; empty doctrine raises ValueError, live slot drift stays loud and non-blocking, and strict raises PromptSlotError (manager-quick retired at C7).,
# ]
def compose_manager_prompt(*, strict: bool = False, source: Path | None = None) -> dict:
    """Compose the body-only native Manager prompt; doctrine drift warns loudly, never refuses.

    Reads :data:`MANAGER_PATH` (or ``source``) through the declarative ``claude_manager`` profile: the
    doctrine's declared slots are replaced with their Claude-native fragments, the native runtime
    section and the shared native context overlay are appended.

    Returns the composition record plus ``source_path`` and ``source_sha256``:
    the composed system prompt as text, the doctrine file's path and byte SHA-256, and the manifest's
    ``kind`` / ``profile`` / ``runtime`` / ``doctrine_source`` / ``sources`` / ``slots_applied`` /
    ``overrides`` / ``prompt_sha256`` / ``bytes`` / ``warnings`` / ``drifted`` / ``drift``.
    Raises ``ValueError`` for an empty doctrine (strict mode also raises
    :class:`prompt_composer.PromptSlotError` on a slot fault or ``PromptCompositionError`` on residual
    OpenCode-only text); it never writes, launches or infers anything.
    """
    path = Path(source) if source is not None else MANAGER_PATH
    raw_bytes = path.read_bytes()
    body = raw_bytes.decode("utf-8")
    if not body.strip():
        raise ValueError(f'the Manager source is empty: {path}')
    composed = prompt_composer.compose(
        'claude_manager', strict=strict, source_overrides={'manager': path})
    return {
        **composed,
        "source_path": str(path),
        "source_sha256": hashlib.sha256(raw_bytes).hexdigest(),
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


# @beacon[
#   id=opc-manager@manager_launch_spec,
#   slice_labels=opc-basic,opc-manager,opc-pane,opc-seat-lifecycle,
#   kind=ast,
#   comment=The ONE builder of a Manager's launch inputs for every route (CLI cold bootstrap, App New Manager, App sub-session) on every engine: Claude gets MANAGER_CWD and the composed+published claude_manager prompt; Neon the agy_manager overlay (cwd left to the host's private workspace); OpenCode the catalog Manager agent (manager-gpt for openai/gpt models). Model and effort fall back to the catalog's launch defaults for the native engines. Explicit caller values always win.,
# ]
def manager_launch_spec(
    engine: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    cwd: str | None = None,
    system_prompt: str | None = None,
    agent: str | None = None,
    strict: bool = False,
) -> dict:
    """Build a Manager's launch inputs once, so the CLI and the App cannot drift apart.

    Returns ``model``, ``effort``, ``cwd``, ``system_prompt``, ``agent`` and, when this call composed the
    prompt, ``prompt`` (the composition record: hashes, bytes, warnings) and ``latest_prompt_path``.
    A value the caller supplied is returned unchanged. Raises ``ValueError`` for an unknown engine."""
    import model_catalog

    spec: dict = {"model": model, "effort": effort, "cwd": cwd, "system_prompt": system_prompt,
                  "agent": agent, "prompt": None, "latest_prompt_path": None}
    if engine == "claude":
        default = model_catalog.claude_launch_descriptor()["launch_default"]
        spec["model"] = model or default["model"]
        spec["effort"] = effort or default["effort"]
        spec["cwd"] = cwd or MANAGER_CWD
        if system_prompt is None:
            prompt = compose_manager_prompt(strict=strict)
            spec["system_prompt"] = prompt["text"]
            spec["prompt"] = prompt
            spec["latest_prompt_path"] = publish_manager_prompt(prompt["text"])
        return spec
    if engine == "antigravity":
        default = model_catalog.antigravity_launch_descriptor()["launch_default"]
        spec["model"] = model or default["model"]
        spec["effort"] = effort or default["effort"]
        if system_prompt is None:
            prompt = compose_agy_manager_prompt(strict=strict)
            spec["system_prompt"] = prompt["text"]
            spec["prompt"] = prompt
        return spec
    if engine == "opencode":
        if agent is None:
            gpt = isinstance(model, str) and model.split("#", 1)[0].startswith("openai/gpt")
            spec["agent"] = OPENCODE_MANAGER_GPT_AGENT if gpt else OPENCODE_MANAGER_AGENT
        return spec
    raise ValueError(f"unknown Manager engine: {engine!r}")
