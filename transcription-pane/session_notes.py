"""One note per session, kept apart from the star file so a note outlives its star."""
from oc_pins import SessionPins


NOTE_LIMIT = 16000


# @beacon[
#   id=opc-pane@SessionNotes,
#   slice_labels=opc-pane,opc-history,
#   kind=ast,
#   comment=Independent session notes in the Library session-notes file with its own WSL lock: permanent session: keys only, whole multi-line text, first-note pinned_at kept across edits, noted stamped whenever the text changes, and an empty note deletes the entry. Never read by the star store, Cards, universe or trimming.,
# ]
class SessionNotes(SessionPins):
    """{schemaVersion: 1, notes: {session:KEY: {pinned_at, note, noted}}}; no note, no entry."""

    # Keeps each entry's note on read. retained holds only program: keys, which _check_key refuses here.
    _retain_programs = True
    _store_name = 'session_notes'
    _payload = 'notes'

    @staticmethod
    def _check_key(key):
        SessionPins._check_key(key)
        if not key.startswith('session:'):
            raise ValueError('a session:<session key> note key is required')

    def set_note(self, key, text):
        """Set the session's note ('' or only whitespace clears it); line breaks are kept as \\n."""
        self._check_key(key)
        if not isinstance(text, str):
            raise ValueError('a note is text')
        text = text.replace('\r\n', '\n').replace('\r', '\n').strip()
        if len(text) > NOTE_LIMIT:
            raise ValueError(f'a note is at most {NOTE_LIMIT} characters')

        def change(notes):
            entry = notes.get(key)
            if not text:
                return None, notes.pop(key, None) is not None
            if entry is not None and entry.get('note') == text:
                return dict(entry), False
            # noted: when the text last changed (additive; the first note's pinned_at stays as it was).
            notes[key] = {**(entry or {'pinned_at': self.clock()}), 'note': text, 'noted': self.clock()}
            return dict(notes[key]), True

        return self._change(change)
