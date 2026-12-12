"""The one loader for History, trimming, the Manager Library, archiving measurement and History's trim-plan retention.

The repository file overrides DEFAULTS; OC_SESSION_HISTORY_CONFIG selects a file
instead. Bad files/values never block work. Problems are retained for history status
to report, not printed by readers. Paths expand against HOME at each load.
`library_dir` is the Manager Library on E: (Dan's one backup folder): its fixed
`item-favorites/` (☆ items) and `app-marks/` (every other mark) are derived here,
never configured twice. Every mark lock lives under the WSL `lock_dir`.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path


DEFAULTS = {
    'view_window_days': 7,
    'view_wide_window_days': 30,
    'idle_unsealed_days': 90,
    'universe_idle_scan_minutes': 10,
    'sweep_idle_hours': 24,
    'sweep_every_hours': 24,
    'sweep_start_delay_minutes': 10,
    'sweep_check_minutes': 15,
    'export_grain': 'month',
    'export_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary/history',
    'originals_dir': 'full-originals',
    'archive_path': '~/.local/state/opencode-companion/history/archive.sqlite3',
    'library_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary',
    'lock_dir': '~/.local/state/opencode-companion/transcription-pane',
    'trim_sealed_days': 7,
    'trim_freestanding_days': 7,  # a conversation of no program: ended and idle this long (Dan, 11-27)
    'trim_program_idle_days': 7,  # in a program not sealed: idle this long before the program's own newest activity
    'trim_enabled': False,
    'measure_dir': '~/.local/state/opencode-companion/archive/measure',
    'measure_keep': 30,
    'retention_rules_enabled': False,
    'trim_plans_keep': 3,
    # 🔒 Seals of archived programs (local Dock under ARCHIVES in Manager Sessions): seal notes of archived roots.
    'seals_dock': '28738ef5-af91-48e5-a70c-8ac757727068',
    # The Manager's Board: a full program sealed from the Manager App loses its row there.
    'seal_board': '[ap:QHUADA]',
    # The frozen state's window (MasterSpec [ap:NMAS6N] §5.3-§5.5): W complete work days of the program in
    # day_zone; a release's grace in calendar days; idle_release_after_days 0 = off (idle time is not evidence).
    'window_work_days': 2,
    'day_zone': 'America/New_York',
    'release_grace_days': 2,
    'idle_release_after_days': 0,
}
CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'session-history.json'
_PATH_KEYS = ('export_dir', 'originals_dir', 'archive_path', 'library_dir', 'lock_dir', 'measure_dir')
MARK_STORAGE = {
    'stars': {'file': 'session-pins.json', 'is_folder': False},
    'showcase': {'file': 'sidebar-showcase.json', 'is_folder': False},
    'bookmarks': {'file': 'program-bookmarks.json', 'is_folder': False},
    'session_notes': {'file': 'session-notes.json', 'is_folder': False},
    'names': {'file': 'session-names.json', 'is_folder': False},
    'first_messages': {'file': 'first-messages.json', 'is_folder': False},
    'view_roots': {'file': 'view-roots.json', 'is_folder': False},
    'cards': {'file': 'program-cards', 'is_folder': True},
    'seals': {'file': 'program-seals.jsonl', 'is_folder': False},
    'round_reads': {'file': 'round-reads', 'is_folder': True},
    'view_saved': {'file': 'view-saved.json', 'is_folder': False},
    'model_choices': {'file': 'model-choices.json', 'is_folder': False},
    'item_tags': {'file': 'item-tags.json', 'is_folder': False},
}
MARK_FILES = {key: storage['file'] for key, storage in MARK_STORAGE.items()}
# Folder marks: one Library folder of documents, and one WSL lock folder of the same name.
FOLDER_MARKS = frozenset(key for key, storage in MARK_STORAGE.items() if storage['is_folder'])


@dataclass(frozen=True)
class Settings:
    """Loaded flat settings and diagnostics for the status command (no reader output)."""

    view_window_days: int | float
    view_wide_window_days: int | float
    idle_unsealed_days: int | float
    universe_idle_scan_minutes: int | float
    sweep_idle_hours: int | float
    sweep_every_hours: int | float
    sweep_start_delay_minutes: int | float
    sweep_check_minutes: int | float
    export_grain: str
    export_dir: str
    originals_dir: str
    archive_path: str
    library_dir: str
    lock_dir: str
    trim_sealed_days: int | float
    trim_freestanding_days: int | float
    trim_program_idle_days: int | float
    trim_enabled: bool
    measure_dir: str
    measure_keep: int | float
    retention_rules_enabled: bool
    trim_plans_keep: int | float
    seals_dock: str
    seal_board: str
    window_work_days: int | float
    day_zone: str
    release_grace_days: int | float
    idle_release_after_days: int | float
    problems: tuple[str, ...] = ()

    @property
    def item_favorites_dir(self) -> str:
        """The ☆ item store (index.json + bodies/) in the Manager Library."""
        return os.path.join(self.library_dir, 'item-favorites')

    @property
    def app_marks_dir(self) -> str:
        """The home of every non-item mark of record in the Manager Library."""
        return os.path.join(self.library_dir, 'app-marks')

    def mark_path(self, name: str) -> str:
        return os.path.join(self.app_marks_dir, MARK_FILES[name])

    def mark_lock(self, name: str) -> str:
        filename = MARK_FILES[name]
        return os.path.join(self.lock_dir, filename if name in FOLDER_MARKS else filename + '.lock')

    @property
    def item_favorites_lock(self) -> str:
        return os.path.join(self.lock_dir, 'item-favorites.lock')

    @property
    def cutover_dir(self) -> str:
        return os.path.join(self.lock_dir, 'marks-cutover')

# @beacon[
#   id=opc-history@oc_history_settings.load,
#   slice_labels=opc-history,opc-app-surface,
#   kind=ast,
#   comment=The one flat settings reader including measurement output directory and keep count: repository or env-selected JSON over DEFAULTS with diagnostics and no range gates; paths expand at load. Mark homes derive from library_dir and locks from lock_dir; relative originals_dir follows export_dir.,
# ]
def load() -> Settings:
    """Load settings without caching, printing, range gates or startup failures.

    Durations accept JSON numbers (not Booleans); switches and strings retain their
    own types. An alternate file replaces the repository override, not DEFAULTS.
    A relative originals_dir is a folder under export_dir; an absolute one stands alone.
    library_dir holds item-favorites/ and app-marks/; all mark locks use lock_dir.
    Every mark path is derived by Settings, with no per-store path setting.
    Measurement uses the same path expansion and numeric type rules, not a second loader.
    """
    values, problems = dict(DEFAULTS), []
    path = Path(os.path.expanduser(os.environ.get('OC_SESSION_HISTORY_CONFIG', str(CONFIG_PATH))))
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:
        data = {}
        problems.append(f'{path}: {error}')
    if not isinstance(data, dict):
        problems.append(f'{path}: expected a JSON object; using defaults')
        data = {}
    for key, default in DEFAULTS.items():
        if key not in data:
            continue
        value = data[key]
        valid = type(value) in (int, float) if type(default) is int else type(value) is type(default)
        if valid:
            values[key] = value
        else:
            problems.append(f'{key}: wrong type {type(value).__name__}; using default {default!r}')
    for key in _PATH_KEYS:
        values[key] = os.path.expanduser(values[key])
    values['originals_dir'] = os.path.join(values['export_dir'], values['originals_dir'])
    return Settings(**values, problems=tuple(problems))
