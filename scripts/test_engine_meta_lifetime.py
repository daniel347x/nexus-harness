"""A session's lifetime class ([ap:E7O4O0] §3.1, U05 [ap:DJYJQ4]) as Meta answers it: what its start stamped, through
the canonical card; legacy Rule C infers job for a seat, while a genuinely unclassified session reads unknown."""
from __future__ import annotations

from engine.meta import index, vocab
import session_card
from test_engine_meta import C1, P, T0, card, meta_over


def test_a_sessions_class_is_its_stamp_and_unknown_without_one():
    stamped = vocab.opencode(vocab.Start("seat", quick=True, program=P, socket="[ap:SOCK01]"))
    opencode = {"id": "ses_stamped", "title": "a quick worker", "metadata": stamped,
                "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    bare = {"id": "ses_bare", "title": "an older worker", "metadata": {"kind": "seat", "program": P},
            "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    unclassified = {"id": "ses_unclassified", "metadata": {},
                    "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    labels, _ = vocab.claude(vocab.Start("conductor", program=P, conductor=(None, 1)))
    meta = meta_over(roots={P: {"name": f"{P} Demo #prog-root", "note": ""}},
                     opencode=[opencode, bare, unclassified],
                     claude=[card(C1, labels=labels)])
    assert stamped["lifetime_class"] == "job"
    assert meta.session("ses_stamped").lifetime_class == "job"
    assert meta.session("ses_bare").lifetime_class == "job"
    assert meta.step(T0)["errors"] == []
    legacy = index.session(meta.store, "ses_bare")
    assert legacy["facts"]["card1"]["class"] == "job"
    assert session_card.lifetime_class(bare["metadata"]) == "job"
    assert meta.session("ses_unclassified").lifetime_class == "unknown"
    assert index.session(meta.store, "ses_unclassified")["lifetime_class"] is None
    assert meta.session(C1).lifetime_class == "conductor"
