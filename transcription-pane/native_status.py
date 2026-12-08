"""🧬 Runtime compatibility: one bounded, cached reading of `oc.sh native status --json` for the title-bar item.

    GET /api/native/status    {schemaVersion, ok, readAt, reading {schema, at, inventory, items, unread, runtimes}}

server.Handler._native_status_route → NativeStatus.status() → one `bash ‹the newest published scripts/oc.sh›
native status --json` child in its own process group on a worker thread (standing_agents.run_child), never in a
request thread, stopped after CHILD_SECONDS. The entry is resolved once from `published_source`, so the child runs
the newest published snapshot and its inventory, not the App's startup commit. The in-flight share, the 45 s reuse
and the child runner are BackupStatus's own; only the read differs. The answer is the CLI's own six-key reading,
untouched: nothing is projected, nothing is stored. When to show a box is the page's (static/native-warning.js:
at the first good reading with items, and it hides on a good empty one or after three missed polls).
"""
from __future__ import annotations

from pathlib import Path
import sys

import backup_status

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import published_source  # noqa: E402  (the newest published scripts/oc.sh, never this snapshot's)

SCHEMA = 1


def stable_oc_sh() -> Path:
    """The newest published `scripts/oc.sh`: its inventory is the one this reading is judged by."""
    return Path(published_source.stable_entry("scripts/oc.sh", origin=__file__))


# @beacon[
#   id=opc-pane@NativeStatus,
#   slice_labels=opc-pane,opc-runtime-compat,
#   kind=ast,
#   comment=The runtime-compatibility item over GET /api/native/status; informs, never acts: one `bash ‹published scripts/oc.sh› native status --json` child through BackupStatus's runner, in-flight share and 45 s reuse, answered as the CLI's own six-key reading when it exits 0 with a list of items, else ok false with the error and never kept.,
# ]
class NativeStatus(backup_status.BackupStatus):
    def __init__(self, *, oc_sh=None, **kwargs):
        super().__init__(oc_sh=oc_sh or stable_oc_sh(), **kwargs)

    def _read(self):
        code, data, text, err = self._child(["native", "status", "--json"])
        if code == 0 and isinstance(data, dict) and isinstance(data.get("items"), list):
            return {"schemaVersion": SCHEMA, "ok": True, "readAt": int(self.clock() * 1000), "reading": data}
        what = "no output" if not text else "output that is not its status JSON"
        tail = backup_status._tail(err)
        return {"schemaVersion": SCHEMA, "ok": False, "readAt": int(self.clock() * 1000),
                "error": f"oc.sh native status --json gave {what} "
                         f"({'no exit: stopped' if code is None else f'exit {code}'})" + (f": {tail}" if tail else "")}
