"""A program's shape for the Running card (spec [ap:VXED27] §8, §25 MA; Conversation view's terms [ap:WYIEQK]): Meta's
answer ``program(p, shape=True).shape``, read from Meta's index on the live store read-only, for the browser's own SVG
renderer (static/program-shape.js) to draw.

    read(core, *, meta=None, limit=LIMIT) -> the shape (a JSON dict)    raises NoSuchProgram · TooLarge

It never writes (AppRoomHub owns the short read-only connection), never reads the Library's shape files (exports,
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
#   comment=The Running card's bounded Meta shape for one program core through AppRoomHub; an injected Meta remains available to pure tests. NoSuchProgram and TooLarge preserve 404 and 413 while engine unavailability propagates as 503.,
# ]
def read(core: str, *, meta=None, limit: int = LIMIT) -> dict:
    """``meta.program('[ap:CORE]', shape=True).shape``: the program's lanes of legs, tenures, support and markers with
    its ``shape_version``; raises ``engine.meta.NoSuchProgram`` when no source has it, ``TooLarge`` past ``limit``."""
    if meta is None:
        from app_room_hub import get_hub
        return get_hub().program_shape(core, limit=limit)
    shape = meta.program(f"[ap:{core}]", shape=True).shape
    if len(json.dumps(shape, ensure_ascii=False).encode()) > limit:
        raise TooLarge(f"the program's shape is larger than {limit} bytes; not cropped")
    return shape
