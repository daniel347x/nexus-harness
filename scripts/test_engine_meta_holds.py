"""The typed decider and the claims reading ([ap:E7O4O0] §2.6, §3.3; U05 [ap:DJYJQ4]): a decider is never prose, and
Program Core reads claims without admitting any as a hold (admission is the host build's, [ap:MMKPV7])."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.meta import vocab
from engine.meta.holds import DECIDER_KINDS, claims_of, decider
from test_engine_meta import P, T0, build


def test_a_decider_is_a_kind_and_one_reference_never_prose():
    # every decider carries attested (P3 [ap:Y1I5DT] §4.4, E1.1), false unless the host proved the caller
    assert decider("history", "trim plan 2026-12-06T19:00Z") == {"kind": "history",
                                                                 "ref": "trim plan 2026-12-06T19:00Z", "attested": False}
    assert decider("session", "cc-00000000-0000-4000-8000-000000000001")["kind"] == "session"   # CF-08
    assert decider("unknown") == {"kind": "unknown", "ref": None, "attested": False}
    assert set(DECIDER_KINDS) >= {"collector", "keeper", "watch_seat", "manager", "dan", "history", "unknown"}
    for kind, ref in (("someone", None), ("manager", "closed it because\nit looked idle"), ("dan", " "),
                      ("collector", {"rule": "grace"}), ("collector", True)):
        with pytest.raises(ValueError):
            decider(kind, ref)


def test_claims_are_read_and_never_admitted():
    assert claims_of("s1") == []
    # a base claim stands only while the session is registered in the seat-base map (P3 [ap:Y1I5DT] E1.4)
    assert [c["class"] for c in claims_of("s1", lifetime_class="base")] == []
    got = claims_of("s1", role="watch", lifetime_class="base", watches=2, base_registered=True)
    assert [c["class"] for c in got] == ["tenure", "base", "watch"]
    assert all(c["admitted"] is False and c["expiry"] is None for c in got)


def test_meta_reads_a_standing_tenure_and_a_retained_base():
    base = {"id": "ses_base0001", "title": "a parked base",
            "metadata": vocab.opencode(vocab.Start("warm", quick=True, program=P)),
            "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    holder = {"id": "ses_watch001", "title": "the watch seat", "metadata": {"kind": "seat", "program": P},
              "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    seats = SimpleNamespace(holder=lambda role: SimpleNamespace(session="ses_watch001") if role == "watch" else None)
    meta, f, _ = build()
    meta.seats = seats
    for s in (base, holder):
        f["opencode"].write(s)
    assert meta.step(T0)["errors"] == []
    assert meta.claims(["ses_base0001"])["ses_base0001"] == []          # stamped base, not registered (E1.4)
    meta.feeds["seatbases"] = SimpleNamespace(read=lambda: {"b1": "ses_base0001"})   # the seat-base map
    got = meta.claims(["ses_base0001", "ses_watch001", "ses_unseen01"])
    assert [c["class"] for c in got["ses_base0001"]] == ["base"]
    assert [(c["class"], c["ref"]) for c in got["ses_watch001"]] == [("tenure", "role:watch")]
    assert got["ses_unseen01"] == []
