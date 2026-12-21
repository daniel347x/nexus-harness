"""The one fail-closed loader for History, trimming, Manager Library, archiving measurement, and trim-plan retention.

Reads the repository JSON file (or an explicit ``path=`` supplied by the caller) over DEFAULTS
without ambient environment overrides, range gates, or silent fallback. Missing, unreadable,
malformed, non-object, unknown-key, or wrong-type JSON raises loudly. Paths expand against HOME
at each load; a relative ``originals_dir`` follows ``export_dir`` while an absolute one stands alone.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path


DEFAULTS = {
    'view_window_days': 7,
    'view_wide_window_days': 30,
    'retention_days': None,
    'export_grain': 'month',
    'export_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary/history',
    'originals_dir': 'full-originals',
    'archive_path': '~/.local/state/opencode-companion/history/archive.sqlite3',
    'library_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary',
    'lock_dir': '~/.local/state/opencode-companion/transcription-pane',
    'measure_dir': '~/.local/state/opencode-companion/archive/measure',
    'measure_keep': 30,
    'trim_plans_keep': 3,
    # 🔒 Seals of archived programs (local Dock under ARCHIVES in Manager Sessions): seal notes of archived roots.
    'seals_dock': '28738ef5-af91-48e5-a70c-8ac757727068',
}
CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'session-history.json'
_PATH_KEYS = ('export_dir', 'originals_dir', 'archive_path', 'library_dir', 'lock_dir', 'measure_dir')


@dataclass(frozen=True)
class Settings:
    """Loaded flat settings for History, archiving measurement, and trim-plan retention."""

    view_window_days: int | float
    view_wide_window_days: int | float
    retention_days: int | float | None
    export_grain: str
    export_dir: str
    originals_dir: str
    archive_path: str
    library_dir: str
    lock_dir: str
    measure_dir: str
    measure_keep: int | float
    trim_plans_keep: int | float
    seals_dock: str


# @beacon[
#   id=opc-history@oc_history_settings.load,
#   slice_labels=opc-history,opc-app-surface,
#   kind=ast,
#   comment=Fail-closed History settings reader with no ambient overrides: retention_days is unset until Dan chooses a positive finite number; every other key retains its declared type. Expand paths against HOME and resolve relative originals_dir under export_dir.,
# ]
def load(path: Path | str | None = None) -> Settings:
    """Load settings fail-closed without caching, printing, env overrides, or range gates.

    Numeric fields accept JSON numbers (not Booleans); switches and strings retain their
    exact types. Any missing/unreadable/malformed file, non-object JSON root, unknown key,
    or type mismatch raises loudly instead of falling back to DEFAULTS. A relative
    ``originals_dir`` joins onto ``export_dir``; an absolute one stands alone.
    """
    target = CONFIG_PATH if path is None else Path(os.path.expanduser(str(path)))
    data = json.loads(target.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{target}: expected a JSON object, got {type(data).__name__}')
    extra = sorted(set(data) - set(DEFAULTS))
    if extra:
        raise ValueError(f"{target}: unknown setting key(s): {', '.join(extra)}")
    values = dict(DEFAULTS)
    for key, value in data.items():
        if key == 'retention_days':
            if value is not None and (
                type(value) not in (int, float) or not math.isfinite(value) or value <= 0
            ):
                raise ValueError(f'{target}: retention_days must be unset or a positive finite number')
            values[key] = value
            continue
        default = DEFAULTS[key]
        valid = type(value) in (int, float) if type(default) is int else type(value) is type(default)
        if not valid:
            raise ValueError(
                f'{target}: {key}: wrong type {type(value).__name__} (expected {type(default).__name__})'
            )
        values[key] = value
    for key in _PATH_KEYS:
        values[key] = os.path.expanduser(values[key])
    values['originals_dir'] = os.path.join(values['export_dir'], values['originals_dir'])
    return Settings(**values)
