"""A session's lifetime class ([ap:E7O4O0] §3.1, U05 [ap:DJYJQ4]) as Meta answers it: what its start stamped, through
``vocab.class_of``; ``unknown`` for an unstamped session (held, never given the shortest grace)."""
from __future__ import annotations

from engine.meta import vocab
from test_engine_meta import C1, P, T0, card, meta_over


def test_a_sessions_class_is_its_stamp_and_unknown_without_one():
    stamped = vocab.opencode(vocab.Start("seat", quick=True, program=P, socket="[ap:SOCK01]"))
    opencode = {"id": "ses_stamped", "title": "a quick worker", "metadata": stamped,
                "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    bare = {"id": "ses_bare", "title": "an older worker", "metadata": {"kind": "seat", "program": P},
            "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    labels, _ = vocab.claude(vocab.Start("conductor", program=P, conductor=(None, 1)))
    meta = meta_over(roots={P: {"name": f"{P} Demo #prog-root", "note": ""}}, opencode=[opencode, bare],
                     claude=[card(C1, labels=labels)])
    assert stamped["lifetime_class"] == "job"
    assert meta.session("ses_stamped").lifetime_class == "job"
    assert meta.session("ses_bare").lifetime_class == "unknown"
    assert meta.session(C1).lifetime_class == "conductor"
