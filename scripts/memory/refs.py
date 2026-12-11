"""Source identities shared by the History and App-note readers.

The store accepts these opaque document keys and an optional final ¶ chunk
number. App item identity is parsed by the App's single grammar, not copied.
"""
from __future__ import annotations

from pathlib import Path
import sys

from memory.vocab import load_vocab

REF_PREFIXES: tuple[str, ...] = load_vocab().prefix_order


def split_chunk(ref: str) -> tuple[str, int | None]:
    key, sep, seq = ref.rpartition("¶")
    return (key, int(seq)) if sep and seq.isdigit() else (ref, None)


def history_ref(session: str, message: str) -> str:
    return f"h:{session}#{message}"


def history_parts(ref: str) -> tuple[str, str]:
    key, _ = split_chunk(ref)
    session, _, message = key.removeprefix("h:").rpartition("#")
    return session, message


# @beacon[
#   id=opc-memory@item_target,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Translates an App item key through its single canonical grammar into a History source ref retaining source session message and optional call identity.,
# ]
def item_target(key: str) -> dict:
    """Decode a message or call key; retain call identity beside its parent ref."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "transcription-pane"))
    from item_keys import parse
    session, message, call = parse(key)
    return {"ref": history_ref(session, message), "history_key": session,
            "message_id": message, "call_id": call, "item_key": key}


def note_ref(item_key: str, part: str) -> str:
    """The part is dan or summary; view and session keys retain their App identity."""
    return f"app-note:{item_key}#{part}"


def reply_ref(session: str, turn: str, section: int) -> str:
    return f"reply:{session}#{turn}/{section}"
