"""Meta's files in the Manager Library (spec [ap:VXED27] §8, §21): exports of the store's journal, never a second
record. Each program has a folder ``‹library_dir›/engine/programs/‹CORE›/`` (a path relative to ``library_dir``,
read from ``config/session-history.json`` by ``oc_history_settings.load()``; nothing absolute in code):

- ``events.jsonl``, the **diary**: that program's journal events, appended once each (``{"t", "k", "id", …}``, about
  120 bytes an event); past 1 MB it is renamed ``events-YYYY-MM.jsonl`` (the month of its last line) and a new one
  starts (§30.3);
- ``shape.json``: the folded shape, rewritten on change at most once a minute per program, written beside it and
  renamed into place.

One writer: Meta's step, appending once per pass per touched program; ``oc.sh meta export`` rewrites one program's
files by hand. Nothing reads them to decide anything.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

ROTATE_BYTES = 1024 * 1024
SHAPE_EVERY = 60.0


def library_root(meta) -> Path | None:
    """``‹library_dir›/engine/programs``; an explicit ``meta.library`` wins. A store with no file (a test's memory
    store) exports nowhere unless a folder is given, so no test ever writes the live Library."""
    if meta.library is not None:
        return Path(meta.library)
    if getattr(meta.store, "path", None) is None:
        return None
    import oc_history_settings
    return Path(oc_history_settings.load().library_dir) / "engine" / "programs"


def folder(meta, handle: str) -> Path | None:
    root = library_root(meta)
    core = (re.search(r"ap:([A-Za-z0-9]+)", str(handle)) or [None, None])[1]
    return None if root is None or not core else root / core.upper()


def _last(where: Path) -> tuple[int, float | None]:
    """(id, time) of the newest event already in the diary (its current file, else its newest rotated one)."""
    files = [where / "events.jsonl"] + sorted(where.glob("events-*.jsonl"), reverse=True)
    for path in files:
        try:
            with open(path, "rb") as stream:
                stream.seek(max(0, path.stat().st_size - 4096))
                tail = stream.read().split(b"\n")
        except OSError:
            continue
        for raw in reversed(tail):
            try:
                line = json.loads(raw)
                return int(line["id"]), float(line["t"])
            except (ValueError, KeyError, TypeError):
                continue
    return 0, None


def line_of(event: dict) -> str:
    """One journal event as its diary line."""
    body = {k: v for k, v in event.items() if k not in ("at", "kind", "module") and v is not None}
    return json.dumps({"t": round(float(event["at"]), 3), "k": event["kind"], **body}, ensure_ascii=False,
                      separators=(",", ":"), sort_keys=False, default=str)


# @beacon[
#   id=engine-meta@export_program,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Meta's Library export of one program (spec VXED27 §8, §21): appends the program's journal events the diary lacks (events.jsonl, once each, rotated by month past 1 MB) and rewrites shape.json (write-then-rename, at most once a minute unless forced), under library_dir/engine/programs/CORE by relative path; exports only, never read to decide anything.,
# ]
def export_program(meta, handle: str, *, now: float, force: bool = False) -> int:
    """Append what the diary lacks and rewrite the shape when anything changed → the lines appended."""
    where = folder(meta, handle)
    if where is None:
        return 0
    last, at = _last(where) if where.exists() else (0, None)
    fresh = [e for e in meta.store.events(program=handle, since=at) if int(e["id"]) > last]
    if not fresh and not force:
        return 0
    where.mkdir(parents=True, exist_ok=True)
    diary = where / "events.jsonl"
    if fresh:
        if diary.exists() and diary.stat().st_size > ROTATE_BYTES:
            month = _month_of_last(diary)
            target = where / f"events-{month}.jsonl"
            n = 2
            while target.exists():
                target, n = where / f"events-{month}-{n}.jsonl", n + 1
            os.replace(diary, target)
        with open(diary, "a", encoding="utf-8") as out:
            out.write("".join(line_of(e) + "\n" for e in fresh))
    shape_file = where / "shape.json"
    stale = not shape_file.exists() or now - shape_file.stat().st_mtime >= SHAPE_EVERY
    if force or stale:
        from . import fold, index
        shape = fold.shape_of(meta, handle, row=index.program(meta.store, handle))
        partial = where / f"shape.json.partial-{os.getpid()}"
        partial.write_text(json.dumps(shape, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(partial, shape_file)
    return len(fresh)


def _month_of_last(diary: Path) -> str:
    from datetime import datetime, timezone
    with open(diary, "rb") as stream:
        stream.seek(max(0, diary.stat().st_size - 4096))
        for raw in reversed(stream.read().split(b"\n")):
            try:
                return datetime.fromtimestamp(float(json.loads(raw)["t"]), timezone.utc).strftime("%Y-%m")
            except (ValueError, KeyError, TypeError):
                continue
    return "unknown"


def export_touched(meta, handles, *, now: float) -> str:
    """The step's export: each touched program's diary and shape → one line of what was written (or "")."""
    if library_root(meta) is None:
        return ""
    written = {h: export_program(meta, h, now=now) for h in handles}
    lines = sum(written.values())
    return f"exported {lines} diary line(s) for {sum(1 for v in written.values() if v)} program(s)" if lines else ""
