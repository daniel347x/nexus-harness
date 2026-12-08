"""Local memory settings: committed defaults, then the user's recursive overlay."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO / "config/memory.json"
_DEFAULT_FILE = DEFAULT_FILE
USER_FILE = Path("~/.config/opencode-companion/memory.json")


class Config(dict):
    """A mapping with attribute access; nested values remain ordinary dictionaries."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def overlay(base: dict, extra: dict) -> dict:
    result = dict(base)
    for key, value in extra.items():
        result[key] = overlay(result[key], value) if isinstance(value, dict) and isinstance(
            result.get(key), dict) else value
    return result


# @beacon[
#   id=memory-config@load,
#   slice_labels=opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Load published memory defaults then crunch seat choices then the selected user overlay; OC_MEMORY_CONFIG can name an isolated overlay without changing other callers. Explicit paths and local path expansion remain supported.,
# ]
def load(path: Path | str | None = None, *, user_path: Path | str | None = None) -> Config:
    """Read defaults, temporary crunch seat choices, then ~/.config/opencode-companion/memory.json.

    Explicit paths are test seams, not alternate production defaults. Path settings
    are expanded strings, usable by both Path and subprocess callers.
    """
    if path is not None:
        default_path = Path(path)
    elif DEFAULT_FILE != _DEFAULT_FILE:
        default_path = Path(DEFAULT_FILE)
    else:
        from published_source import latest_published_root
        default_path = latest_published_root(__file__) / "config/memory.json"
    data = json.loads(default_path.read_text(encoding="utf-8"))
    from claude_crunch import policy
    choices = policy().get("memory_seats")
    if isinstance(choices, dict):
        data["seats"] = overlay(data.get("seats") or {}, choices)
    user = Path(user_path or os.environ.get("OC_MEMORY_CONFIG") or USER_FILE).expanduser()
    if user.is_file():
        extra = json.loads(user.read_text(encoding="utf-8"))
        data = overlay(data, extra)
        for kind, own in (extra.get("seats") or {}).items():
            if isinstance(own, dict) and "model" in own and "agent" not in own:
                data["seats"][kind].pop("agent", None)
    for key in ("index_path", "cache_dir", "state_dir", "nexus_data"):
        if data.get(key):
            data[key] = str(Path(data[key]).expanduser())
    if not data.get("nexus_data"):
        try:
            from oc_export import load_settings
            data["nexus_data"] = str(load_settings().repository.expanduser())
        except (ImportError, OSError, ValueError, AttributeError):
            data["nexus_data"] = "/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data"
    return Config(data)
