"""The Library's append-only seal index; absent or unreadable means unsealed.

Only this module reads/writes the JSON lines. Readers cache by path, mtime and
size; writers use one O_APPEND write and fsync under the loader's WSL lock,
without retries. Only the cut-over rewrites the ledger, under that same lock.

A line is {core, sealed_at, seal, by, at} plus optional `via` (who pressed),
`outcome` (completed | stopped; absent means completed) and `state: reopened`
(an Unseal: it keeps the original sealed_at). `read()` is what every reader
means by "sealed": the latest line per core, minus cores whose latest line is
a reopen. `latest()` keeps the reopen lines for the seal script and the scan.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time

import oc_history_settings
import mark_files


_lock = threading.Lock()  # only the in-process reader cache, not the append path
_cache_path = None
_cache_stamp = None
_cache: dict[str, dict] = {}


# @beacon[
#   id=opc-history@oc_seal_ledger.append,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=Append one Library seal-index JSON line (optional via/outcome extras, or a reopen line that keeps the original sealed_at) under the settings' WSL seal lock with one O_APPEND write plus fsync; no retries. The same lock serializes cut-over rewrites; failures remain the seal caller's to report without undoing its seal.,
# ]
def append(core, sealed_at, seal, by, *, via=None, outcome=None, state=None):
    """Append a seal (or, with state='reopened', an Unseal) in epoch milliseconds under its WSL lock."""
    if outcome not in (None, 'completed', 'stopped') or state not in (None, 'reopened'):
        raise ValueError(f'seal index: bad outcome {outcome!r} or state {state!r}')
    settings = oc_history_settings.load()
    path = Path(settings.mark_path('seals'))
    entry = {'core': core, 'sealed_at': sealed_at, 'seal': seal, 'by': by,
             'at': int(time.time() * 1000)}
    entry.update({key: value for key, value in (('via', via), ('outcome', outcome), ('state', state))
                  if value is not None})
    body = (json.dumps(entry, separators=(',', ':')) + '\n').encode('utf-8')
    with mark_files.locked(settings.mark_lock('seals')):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if os.write(fd, body) != len(body):
                raise OSError('short seal-ledger append')
            os.fsync(fd)
        finally:
            os.close(fd)


def _entry(value):
    """A well-formed ledger line, keeping any extra fields without a migration."""
    return (isinstance(value, dict) and isinstance(value.get('core'), str)
            and re.fullmatch(r'[A-Z0-9]{6}', value['core'])
            and type(value.get('sealed_at')) in (int, float)
            and type(value.get('at')) in (int, float)
            and value.get('by') in ('oc_seal', 'backfill')
            and value.get('outcome', 'completed') in ('completed', 'stopped')
            and value.get('state', 'sealed') in ('sealed', 'reopened')
            and (value.get('seal') is None or (isinstance(value.get('seal'), str)
                 and re.fullmatch(r'\[ap:[A-Z0-9]{6}\]', value['seal']))))


# @beacon[
#   id=opc-history@oc_seal_ledger.read,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sealed set every reader uses: latest well-formed line per core in file order, minus cores whose latest line is a reopen (Unseal); absent/unreadable empty and malformed lines skipped. Shares latest()'s reader cache keyed only by path and mtime/size.,
# ]
def read() -> dict[str, dict]:
    """Programs sealed now: the latest line per core, a reopened core dropped."""
    return {core: entry for core, entry in latest().items() if entry.get('state') != 'reopened'}


def outcome(entry) -> str | None:
    """The one seal-outcome rule for Cards and oc_starred: None unsealed; a line without `outcome` is completed."""
    if not entry or entry.get('state') == 'reopened':
        return None
    return 'stopped' if entry.get('outcome') == 'stopped' else 'completed'


def _entries() -> dict[str, dict]:
    """The shared mtime/size-cached entries (path identity included); callers copy what they hand out."""
    global _cache_path, _cache_stamp, _cache
    path = Path(oc_history_settings.load().mark_path('seals'))
    with _lock:
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            _cache_path, _cache_stamp, _cache = path, None, {}
            return _cache
        if path != _cache_path or stamp != _cache_stamp:
            entries = {}
            try:
                with path.open(encoding='utf-8') as source:
                    for line in source:
                        try:
                            value = json.loads(line)
                        except ValueError:
                            continue
                        if _entry(value):
                            entries[value['core']] = value
            except (OSError, ValueError):
                entries = {}
            _cache_path, _cache_stamp, _cache = path, stamp, entries
        return _cache


def latest() -> dict[str, dict]:
    """Read the Library index, latest line in file order winning (not the largest clock); reopen lines kept."""
    return {core: dict(entry) for core, entry in _entries().items()}


# @beacon[
#   id=opc-history@oc_seal_ledger.get,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=One core's latest seal-index line from the same reader cache latest() uses (a copy, never all entries): a single-program read pays no 770-entry copy. Reopen lines kept; latest() and read() are unchanged.,
# ]
def get(core: str) -> dict | None:
    """One core's latest line (a copy), or None; shares ``latest()``'s cache and invalidation."""
    entry = _entries().get(core)
    return dict(entry) if entry is not None else None
