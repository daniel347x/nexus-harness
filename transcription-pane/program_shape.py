"""A program's shape for the Running card (spec [ap:VXED27] §8, §25 MA; Conversation view's terms [ap:WYIEQK]): Meta's
answer ``program(p, shape=True).shape``, read from Meta's index on the live store read-only, for the browser's own SVG
renderer (static/program-shape.js) to draw.

    read(core, *, meta=None, limit=LIMIT) -> the shape (a JSON dict)    raises NoSuchProgram · TooLarge

It never writes (``oc_meta.open_meta`` opens the store read-only), never reads the Library's shape files (exports,
never a record), walks no inventory and keeps no timer: it is read when a Running card is pinned, and again only when
the pinned program's listed facts change (the strip's own repaint of that card, one read at a time).
"""
from __future__ import annotations

import json

LIMIT = 1024 * 1024        # bytes of one answer: a program's shape is about 5-80 KB; a larger one is refused, never cropped


class TooLarge(ValueError):
    """The shape's JSON is larger than the answer's bound."""


# @beacon[
#   id=opc-pane@program_shape_read,
#   slice_labels=opc-pane,opc-engine,
#   kind=ast,
#   comment=The Running card's shape (spec VXED27 §25 MA): Meta's program(p, shape=True).shape for one program core, from Meta's index on the live store opened read-only (oc_meta.open_meta; an injected meta in tests), bounded by LIMIT bytes (TooLarge, never cropped); NoSuchProgram when no source has it. The route /api/program-shape answers it; nothing else reads or writes here.,
# ]
def read(core: str, *, meta=None, limit: int = LIMIT) -> dict:
    """``meta.program('[ap:CORE]', shape=True).shape``: the program's lanes of legs, tenures, support and markers with
    its ``shape_version``; raises ``engine.meta.NoSuchProgram`` when no source has it, ``TooLarge`` past ``limit``."""
    if meta is None:
        import oc_meta
        meta = oc_meta.open_meta()
    shape = meta.program(f"[ap:{core}]", shape=True).shape
    if len(json.dumps(shape, ensure_ascii=False).encode()) > limit:
        raise TooLarge(f"the program's shape is larger than {limit} bytes; not cropped")
    return shape
