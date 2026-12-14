"""The Manager App's one declarative metadata payload, assembled from the owning registries.

This module serves no HTTP route and serializes no behavior. Registry load errors carry their
source to the route; missing or invalid configuration never becomes an inline default.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import tomllib
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[1]
_SCRIPTS = str(REPO / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import allocator_providers
import anchor_ids
import manager_session_ids
from memory import ids as memory_ids
import model_catalog
import note_saves
import oc_stamp
import marks
import standing_agents
import tool_diff
import view_roots
from engine.seats import roles as standing_roles


class MetadataUnavailableError(Exception):
    """A required metadata source could not be read or validated; there is no substitute."""

    def __init__(self, source: str, reason: str):
        self.source, self.reason = source, reason
        super().__init__(f"{source}: {reason}")


# These display colors move from running-gauges.js into the metadata authority. Keep both
# the existing display spelling and its canonical seat-role spelling for every live color.
_ROLE_COLORS = (
    ("Conductor", "conductor", "#5aa9ff"),
    ("Conductor fork", "conductor_fork", "#2f6fc6"),
    ("quick worker", "quick_worker", "#ffb454"),
    ("implementer", "implementer", "#7bd88f"),
    ("helper", "helper", "#ff7a90"),
    ("Manager", "manager", "#c792ea"),
    ("prompt author", "prompt_author", "#4dd0c1"),
    ("fork / forklift", "fork_forklift", "#f2d45c"),
    ("RECON", "recon", "#ff9e64"),
    ("consolidator", "consolidator", "#8fa8ff"),
    ("findings auditor", "findings_auditor", "#a3d977"),
    ("spec author", "spec_author", "#e58fd0"),
    ("adjudicator", "adjudicator", "#66c7e8"),
    ("allocator", "allocator", "#f08a5d"),
    ("inbox agent", "inbox_agent", "#9be3de"),
    ("test author", "test_author", "#4fbf8b"),
    ("step down implementer", "step_down_implementer", "#b5ecc0"),
    ("focused auditor", "focused_auditor", "#d2f28f"),
    ("adjudicator / verdict", "adjudicator_verdict", "#a6def2"),
    ("piece checker", "piece_checker", "#7fb8cc"),
    ("consolidation auditor", "consolidation_auditor", "#bcc8ff"),
    ("pre-pass / base", "pre_pass_base", "#2fa99b"),
    ("pre-pass fork", "pre_pass_fork", "#8fe3d8"),
    ("test analyst", "test_analyst", "#ffc59e"),
    ("navigator", "navigator", "#e07a3f"),
    ("planner", "planner", "#c9a27e"),
    ("prose worker", "prose_worker", "#e6c3f7"),
    ("readiness reader", "readiness_reader", "#f7b3e6"),
    ("strictness pass", "strictness_pass", "#c76fb0"),
    ("series author", "series_author", "#f5d0ee"),
)

_STORAGE_FAMILIES = (
    ("phone_send_journals", "Phone Send journals", ("pane_m_v1:send:",), ()),
    ("phone_draft_mirror", "Phone draft mirror", (), ("pane_m_v1:draft",)),
    ("phone_originals", "Phone originals", (), ("pane_m_v1:original",)),
    ("main_draft_edit_records", "Main draft edit records", ("pane_m_v1:drafts", "pane_drafts_v1"), ()),
    ("opencode_journals", "OpenCode journals",
     ("pane_m_v1:manager:opencode:", "pane_manager_v1:opencode:"), ()),
    ("phone_controls", "Phone controls", ("pane_m_v1:control:",), ()),
    ("note_edit_records", "Note edit records", ("opc_note_draft_v1:",), ()),
    ("reply_drafts", "Reply drafts", ("pane_reply", "pane_m_v1:reply"), ()),
    ("desktop_send_journals", "Desktop Send journals", ("pane_claude_send_v1",), ()),
    ("desktop_controls", "Desktop controls", ("pane_claude_control_v1",), ()),
    ("desktop_drafts_and_originals", "Desktop drafts and originals", ("pane_manager_original_v1:",),
     ("pane_draft", "pane_manager_draft_v1", "pane_last_sent", "pane_originals_v1")),
    ("view_history", "View history", ("pane_view_history_v1:",), ()),
    ("journal_exports", "Journal exports", ("pane_claude_journal_quarantine_v1",), ()),
    ("settings_and_other", "Settings and other", (), ()),
)

_provider_lock = threading.Lock()
_provider_source: tuple[Any, ...] | None = None


def _source(path: Path, read: Callable[[], Any]) -> Any:
    """Keep the failing registry's identity for the route's metadata_unavailable error."""
    try:
        return read()
    except Exception as error:
        raise MetadataUnavailableError(str(path), str(error)) from error


def _providers(path: Path) -> dict[str, Any]:
    """Reuse the provider projection, invalidating its path-only cache when the file changes."""
    global _provider_source
    with _provider_lock:
        stat = path.stat()  # A missing file must fail even when its old descriptor was cached.
        witness = (path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        if witness != _provider_source:
            allocator_providers.load_provider_data.cache_clear()
        result = allocator_providers.descriptor_dict(path=path)
        _provider_source = witness
        return result


def _pointers(path: Path) -> dict[str, dict[str, str]]:
    """Load the standing-agent display pointers as data, never as a fallback role inventory."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("workflowy_pointers schema_version must be 1")
    agents = data.get("standing_agents")
    if not isinstance(agents, dict) or not agents:
        raise ValueError("workflowy_pointers needs a standing_agents table")
    fields = ("dock", "icon", "name", "dock_name", "history")
    for name, pointer in agents.items():
        if not isinstance(pointer, dict) or any(
            not isinstance(pointer.get(field), str) or not pointer[field].strip() for field in fields
        ):
            raise ValueError(f"standing_agents.{name} needs text fields: {', '.join(fields)}")
    return agents


def _standing(config: Path) -> list[dict[str, Any]]:
    """Join validated held-role declarations to their configured App display pointers."""
    role_path, pointer_path = config / "standing_roles.toml", config / "workflowy_pointers.toml"
    declared = _source(role_path, lambda: standing_roles.load(role_path))
    held = sorted(name for name, role in declared.roles.items() if role.how == "held")
    if not held:
        raise MetadataUnavailableError(str(role_path), "no held standing roles are declared")
    pointers = _source(pointer_path, lambda: _pointers(pointer_path))
    result = []
    for name in held:
        if name not in pointers:
            raise MetadataUnavailableError(str(pointer_path), f"missing display pointer for held role {name}")
        pointer = pointers[name]
        result.append({
            "id": name, "icon": pointer["icon"], "name": pointer["name"], "dock": pointer["dock"],
            "dockName": pointer["dock_name"], "status_words": list(standing_agents.WORDS),
            "history": pointer["history"],
        })
    return result


# @beacon[
#   id=opc-pane@build_metadata,
#   slice_labels=opc-app-surface,opc-pane,opc-marks,opc-programs,
#   kind=ast,
#   comment=Assemble the commit-pinned App metadata v1 payload from all twelve owning descriptor families; read and validate all six backing configuration files fail-closed with source-specific errors, and export only declarative JSON (note: stamp_rows.role_colors and tool_diff currently have zero browser consumers, and _STORAGE_FAMILIES omits pane_claude_launch_v1 while phone OC prefix differs from declared pane_m_v1:manager:opencode:).,
# ]
def build_metadata(*, config_dir: Path | None = None, commit: str | None = None) -> dict[str, Any]:
    """Build all twelve families from their authorities; any unavailable source fails the whole payload."""
    config = Path(config_dir) if config_dir is not None else REPO / "config"
    model_path = config / "models.json"
    provider_path = config / "allocator-providers.json"
    stamp_path = config / "stamp_rows.json"
    native_path = config / "native_surface.toml"
    models = _source(
        model_path,
        lambda: (model_catalog.app_metadata_projection() if config_dir is None
                 else model_catalog.app_metadata_projection(path=model_path)),
    )
    providers = _source(provider_path, lambda: _providers(provider_path))
    stamps = _source(stamp_path, lambda: oc_stamp.descriptor_dict(path=stamp_path))
    agents = _standing(config)
    capabilities = _source(native_path, lambda: tool_diff.capabilities_descriptor(path=native_path))
    if commit is None:
        commit = _source(REPO / ".git", lambda: subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO, text=True, timeout=10,
        ).strip())
    if not isinstance(commit, str) or not commit.strip():
        raise MetadataUnavailableError("commit", "a nonempty companion commit is required")

    memory = memory_ids.grammar_descriptor()
    return {
        "schema_version": 1,
        "commit": commit,
        "models": models,
        "providers": providers,
        "family_display": {family: info["display_name"]
                           for family, info in providers["subscription_families"].items()},
        "marks": marks.Registry().descriptors(),
        "stamp_rows": {
            "roles": [
                {"seat_role_id": row["seat_role_id"], "display_label": row["label"],
                 "display_group": row["display_group"], "code": row["code"], "family": row["family"]}
                for row in stamps["rows"].values()
            ],
            "role_colors": {key: color for label, role_id, color in _ROLE_COLORS for key in (label, role_id)},
        },
        "identities": {
            "anchor": {
                **anchor_ids.grammar_descriptor(),
                "pattern": r"^\[ap:([A-Z0-9]{6})\]$",
                "inline_pattern": r"\[ap:[A-Za-z0-9]{3,16}\]",
            },
            "memory": {
                **memory,
                "patterns": {kind: rf"^{kind}-{memory['day_pattern']}-\d{{{memory['min_seq_digits']},}}$"
                             for kind in memory["counter_kinds"]},
            },
            "manager_session": {
                **manager_session_ids.grammar_descriptor(),
                "prefix": "Manager-Session-",
                "pattern": r"^(?:Manager-Session-)?(\d+(?:-[a-z])?)$",
            },
        },
        "semantic_kinds": ["user", "assistant", "toolCarrier", "receipt", "task", "meta", "system", "shell", "unknown"],
        "note_parts": {
            "kinds": ["dan", "summary", "overview"],
            "sources": ["human_typed", "writer_structured", "model_verified"],
            "labels": {"dan": "Dan", "summary": "Summary", "overview": "Overview"},
            "note_limit": note_saves.NOTE_LIMIT,
        },
        "view_summary": {"skip_headings": list(view_roots.VIEW_SUMMARY_SKIP_HEADINGS)},
        "standing_agents": agents,
        "storage_families": [
            {"id": name, "label": label, "prefixes": list(prefixes), "exact": list(exact),
             **({"fallback": True} if name == "settings_and_other" else {})}
            for name, label, prefixes, exact in _STORAGE_FAMILIES
        ],
        "tool_diff": {
            "capabilities": capabilities, "coords": list(tool_diff.COORDS), "shell_reason": tool_diff.SHELL_REASON,
        },
    }


def etag_for(payload: dict[str, Any]) -> str:
    """Strong commit-pinned ETag over deterministic canonical JSON, including the commit itself."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f'"app-meta-v1-{payload["commit"][:12]}-{digest}"'
