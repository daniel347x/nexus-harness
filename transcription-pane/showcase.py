"""Visual-only 📌 pins in the Library, independent of ★, with their own WSL lock.

The one settings loader supplies both homes; SessionPins supplies the shared
write discipline. Showcase never reads stars, cards, Workflowy or program records.
"""
from oc_pins import SessionPins


# @beacon[
#   id=opc-pane@Showcase,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Visual-only 📌 pins in the Library showcase file with its own WSL lock and showcase payload; inherits the shared strict/verified discipline and canonical keys but opts out of program-star retention. Unpin deletes outright; never touches ★.,
# ]
class Showcase(SessionPins):
    """Independent {schemaVersion: 1, showcase: {key: {pinned_at}}}; no retention."""

    _retain_programs = False
    _store_name = 'showcase'
    _payload = 'showcase'
