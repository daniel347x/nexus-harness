"""The visual-only 📌 showcase store: its own JSON beside the one ★ pin store.

A showcase pin is presentation only. It is never read from or written to the
SessionPins ★ favorites, program cards, Workflowy or program records: the pane
keeps the two files independent, and the same canonical program/session keys
name a showcase pin here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time

import oc_history_settings
from oc_pins import SessionPins

SHOWCASE_FILE = 'sidebar-showcase.json'


def default_path():
    """The showcase file beside the settings ★ store: same folder, its own name."""
    return Path(oc_history_settings.load().pins_path).with_name(SHOWCASE_FILE)


# @beacon[
#   id=opc-pane@Showcase,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The visual-only 📌 store: its own sidebar-showcase.json and showcase payload, never the ★ store; inherits SessionPins' key grammar and locking/atomic replace but opts out of program-star retention so unpin still deletes outright. No cap, expiry or confirmation.,
# ]
class Showcase(SessionPins):
    """Showcase pins -> {key: {pinned_at: epoch seconds}}, in sidebar-showcase.json beside the stars.

    ``path`` is this store's own file and may be omitted; the default is the
    settings ★ store's folder with its own name (``SHOWCASE_FILE``). Keys are the
    canonical session/program keys ``SessionPins`` accepts, but the file, the
    payload (``showcase``) and every entry are this store's own: a showcase pin
    never stars a program, a ★ pin is never a showcase pin, and nothing here reads
    cards, Workflowy or program records. ``all()`` answers every showcase pin,
    ``set(key)`` keeps an existing pin's exact ``pinned_at``, ``set(key, False)``
    removes the entry outright (no retained star metadata), and there is no cap,
    expiry, gate or confirmation.
    """

    _retain_programs = False

    def __init__(self, path=None, clock=time.time):
        super().__init__(Path(path) if path is not None else default_path(), clock)

    def _read(self):
        """This file's own ``showcase`` mapping; missing or unreadable is empty."""
        try:
            stat = self.path.stat()
        except OSError:
            self._cache, self._stamp = {}, None
            return self._cache
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._stamp:
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                pins = data.get('showcase') if isinstance(data, dict) else None
                self._cache = {key: {'pinned_at': value['pinned_at']} for key, value in pins.items()
                               if isinstance(value, dict) and type(value.get('pinned_at')) in (int, float)} \
                    if isinstance(pins, dict) else {}
            except (OSError, ValueError):
                self._cache = {}
            self._stamp = stamp
        return self._cache

    def _write(self, showcase):
        """Atomically replace the 0600 showcase file inside its 0700 folder."""
        body = json.dumps({'schemaVersion': 1, 'showcase': showcase}, ensure_ascii=False, indent=1).encode('utf-8')
        fd, temp = tempfile.mkstemp(prefix='.showcase-', dir=str(self.path.parent))
        try:
            with os.fdopen(fd, 'wb') as target:
                os.fchmod(target.fileno(), 0o600)
                target.write(body)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        self._stamp = None
