"""One note per session, kept apart from the star file so a note outlives its star."""
from oc_pins import SessionPins
import note_saves
import mark_files


NOTE_LIMIT = 16000


# @beacon[
#   id=opc-pane@SessionNotes,
#   slice_labels=opc-pane,opc-history,
#   kind=ast,
#   comment=Independent session notes use their existing SessionPins thread and WSL locks and unchanged notes payload. C8 preserves exact versions before replacement and returns a locked snapshot; first pinned_at stays and noted changes only with text. Legacy note normalization and empty deletion remain; no star Cards universe or trim effects.,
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
        """Legacy delegate retaining normalization and the entry-or-None return, through the common C8 saver."""
        return self.save_note(key, {'note': text})['notes'].get(key)

    def save_note(self, key, payload):
        """Save only this session's note under its inherited locks and fresh read; ACK the published snapshot."""
        self._check_key(key)
        request = note_saves.request('session', key, payload, normalize=note_saves.normalized)

        def change(notes):
            entry = notes.get(key)
            current = (entry or {}).get('note') or ''
            result = note_saves.save(request, current, self.path.parent / 'recovery')
            if result['current'] != current:
                if not result['current']:
                    notes.pop(key, None)
                else:
                    notes[key] = {**(entry or {'pinned_at': self.clock()}),
                                  'note': result['current'], 'noted': self.clock()}
                # The inherited _change owns both locks/read. Publish here so its callback can also capture
                # revision and entries before unlocking; False prevents a second inherited publication.
                self._write(notes)
            reply = note_saves.attach({'schemaVersion': 1, 'notes': {k: dict(v) for k, v in notes.items()}},
                                      {key: result}, note_saves.revision(self.path))
            return reply, False

        return self._change(change)

    def note_versions(self, key):
        self._check_key(key)
        with self.lock, self._sidecar():
            state, data, error = mark_files.read_document(self.path)
            if state != 'absent' and not (state == 'ok' and isinstance(data, dict)):
                raise OSError(f'session notes cannot be read: {error or state}')
            notes = (data or {}).get('notes') or {}
            return note_saves.versions(self.path.parent / 'recovery', 'session', key,
                                       (notes.get(key) or {}).get('note') or '', note_saves.revision(self.path))
