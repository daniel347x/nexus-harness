"""The 🔖 program-only store and shape; routes and readers belong to U5."""
import re

from oc_pins import SessionPins


# @beacon[
#   id=bookmarks@Bookmarks,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Independent program-only 🔖 marks in the Library bookmarks file with its own WSL lock; keeps pinned_at on repeat set and deletes outright on unset. Shares SessionPins discipline only; no ★/📌 reads or trimming/Cards integration.,
# ]
class Bookmarks(SessionPins):
    """{schemaVersion: 1, bookmarks: {program:CORE: {pinned_at}}}, with no retention."""

    _retain_programs = False
    _store_name = 'bookmarks'
    _payload = 'bookmarks'

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not re.fullmatch(r'program:[A-Z0-9]{6}', key):
            raise ValueError('a program:<CORE> bookmark key is required')

    def get(self, key):
        self._check_key(key)
        return super().get(key)
