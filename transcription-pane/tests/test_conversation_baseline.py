"""Version-observer helper test retained from C13 baseline; pre-D2 held-ACK race test retired per [ap:H72OHQ]."""
import json
import unittest


def contains_exact_words(value, text):
    if isinstance(value, str):
        return value == text
    if isinstance(value, dict):
        return any(contains_exact_words(part, text) for part in value.values())
    if isinstance(value, list):
        return any(contains_exact_words(part, text) for part in value)
    return False


# @beacon[
#   id=opc-pane-tests@ConversationBackendBaseline,
#   slice_labels=opc-pane,opc-conversation,
#   kind=ast,
#   comment=Verifies contains_exact_words distinguishes exact kept version entries from current-only text; pre-D2 JSON/held-ACK race baseline retired per [ap:H72OHQ] and [ap:S864VJ] §6.,
# ]
class ConversationBackendBaseline(unittest.TestCase):
    def test_version_observer_distinguishes_exact_kept_words_from_only_current(self):
        a, b = 'A exact\nwords 🌱', 'B exact replacement'
        self.assertTrue(contains_exact_words(json.loads(json.dumps({'kept': [{'submitted': a}], 'current': b})), a))
        self.assertFalse(contains_exact_words({'current': b}, a))


if __name__ == '__main__':
    unittest.main()
