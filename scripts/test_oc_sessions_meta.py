"""The snapshot on Meta (spec [ap:VXED27] §5 M2 and C7): its programs, members, Conductor now and states are Meta's
answers, asked of the real Meta on in-memory adapters with its index built ([ap:RVDI86]: never a stubbed answer), from
async code (``programs_from_meta`` asks Meta on a worker thread: the records adapter's reads run loops of their own)."""
from __future__ import annotations

import asyncio

import pytest

import oc_sessions as S
from test_engine_meta import T0, meta_indexed

P, Q = "[ap:PROGAA]", "[ap:PROGBB]"
MS = int(T0 * 1000)
NOTE = ('```yaml\nprogram_interface:\n  seal: null\n  sessions:\n    - number: 1\n      opencode_session_id: ses_c1\n'
        '      report: "[ap:REPRT1]"\n    - number: 2\n      opencode_session_id: ses_c2\n```\n')


def oc(sid, *, title=None, parent=None, minute=0, **metadata):
    s = {"id": sid, "title": title or sid, "time": {"created": MS + minute * 60_000, "updated": MS + minute * 60_000},
         "cost": 0.5, "metadata": metadata}
    return {**s, "parentID": parent} if parent else s


SESSIONS = [
    oc("ses_c1", title=f"{P}-001 · Demo", minute=1),                       # registry -001 (its report pointer)
    oc("ses_w", parent="ses_c1", minute=2),                                # a subagent worker of -001
    oc("ses_seat", minute=3, program=P, kind="seat", conductor_n=1, socket="[ap:SOCK01]"),
    oc("ses_h", minute=4, program=P, kind="helper", parent_seat="ses_seat", socket="[ap:HELP01]"),
    oc("ses_title", title=f"{P}-001 ▸ seat · ask", minute=5),              # a seat named by its title alone
    oc("ses_q", minute=6, program=Q, kind="seat"),                         # Q: known by its sessions, never its root
    oc("ses_hc", minute=8, program=P, kind="helper", parent_seat="ses_c1", conductor_sid="ses_c1"),   # led by -001
    oc("ses_probe01", title="probe · one", minute=7),                            # no program: Unattributed
]
# -002 is bound to ses_c2, which is no longer on the server: Meta's Conductor now is none (C7 named -002, the highest)
ROOTS = {P: {"name": f"{P} 🧪 Demo program #prog-root", "note": NOTE,
             "registry": [{"number": 1, "opencode_session_id": "ses_c1"},
                          {"number": 2, "opencode_session_id": "ses_c2"}]}}


def file_tenures():
    """The same registry rows in the file store: ``programs_from_meta`` drains each root's Conductor Report pointers
    from ``Room.open()`` (its own file store), not from the in-memory Meta the rest of the snapshot reads."""
    from fixtures.w1_fixtures import prepare_file_store, put_tenures
    rows = [dict(row, state="stopped") for row in ROOTS[P]["registry"]]
    rows[0]["report_ap"] = "[ap:REPRT1]"
    store = prepare_file_store()
    try:
        with store.write("seats") as tx:
            put_tenures(tx, P, rows)
    finally:
        store.close()


def indexed(*args, **kwargs):
    """The indexed Meta over these facts, the fixture registry seeded as ended tenures (W4-A's one authority), in the
    in-memory Meta and in the file store its report-pointer drain opens."""
    kwargs.setdefault("tenures", {P: [dict(row, state="stopped") for row in ROOTS[P]["registry"]]})
    file_tenures()
    return meta_indexed(*args, **kwargs)


class WF:
    """The snapshot's own root read: name, #oc-persist and the Conductor Report pointers."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def read_note(self, handle):
        if handle != P:
            raise LookupError(f"no root {handle}")
        return f"[name: not editable] {P} 🧪 Demo program #prog-root #oc-persist", NOTE


@pytest.fixture
def snapshot(monkeypatch):
    monkeypatch.setattr(S, "Workflowy", WF)
    monkeypatch.setattr(S, "_account_session", lambda s: s)
    import oc_seal_ledger
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})

    def run(meta, only=None):
        return asyncio.run(S.programs_from_meta(SESSIONS, only, meta=meta))
    return run


def test_the_snapshots_programs_conductor_members_and_states_are_metas(snapshot):
    meta = indexed(roots=ROOTS, opencode=SESSIONS, busy={"ses_c1"})
    progs, rest, states, coverage = snapshot(meta)
    by = {p.handle: p for p in progs}
    assert set(by) == {P, Q} and [s["id"] for s in rest] == ["ses_title", "ses_probe01"]
    p = by[P]
    # its Conductor now is Meta's; W4-A P3 makes seats_tenures' OPEN row the only holder, so rows seeded closed say
    # no registry row bound (never C7's highest number, -002)
    assert p.conductor is None and S.current(p) == "no registry" and "current -002" not in S.program_row(p, states)
    assert (p.name, p.persisted, p.report_of_n) == ("Demo program", True, {1: "[ap:REPRT1]"})
    # laid out by each member's own links (display only): -001 is its tenure; worker and stamped seats under it
    assert list(p.conductors) == [1] and p.conductors[1].sid == "ses_c1" and not p.orphans
    under = {n.sid: n for n in p.conductors[1].children}
    assert set(under) == {"ses_w", "ses_seat", "ses_hc"} and under["ses_w"].kind == "worker"
    assert under["ses_hc"].kind == "helper"      # a helper its Conductor leads directly (the old ladder: Unattributed)
    assert [(h.sid, h.kind) for h in under["ses_seat"].children] == [("ses_h", "helper")]
    assert states["ses_c1"] == "busy" and states["ses_probe01"] == "idle" and p.busy(states) == 1
    row = S.program_row(p, states)
    assert row.startswith("🟢 ") and "· 5 sessions · 1 busy · last " in row and "📌 persisted" in row
    # Q is known to Meta only by its sessions (its root unread): listed with its member, read on Meta's cold path
    assert [n.sid for n in by[Q].nodes()] == ["ses_q"] and by[Q].read_error
    assert S.coverage_note(coverage) == ""


def test_an_unread_opencode_reads_unknown_never_idle_and_refuses_a_delete(snapshot):
    meta = indexed(roots=ROOTS, opencode=SESSIONS, busy={"ses_c1"})

    def down(*_, **__):
        raise ConnectionError("the server is down")
    meta.feeds["opencode"].page = down
    meta.step(T0 + 5)                                       # the keeper's look: OpenCode now silent
    progs, rest, states, coverage = snapshot(meta)
    assert {states[s["id"]] for s in SESSIONS} == {"UNKNOWN"}
    p = next(p for p in progs if p.handle == P)
    row = S.program_row(p, states)
    assert row.startswith("❔ ") and "idle" not in row            # a lower bound, UNKNOWN states: never a pick
    # no open tenure while OpenCode is unread: NO_ROW is what the reader says ("no registry"), never a guessed holder
    assert "· no registry · at least 5 sessions, unread: opencode · 5 UNKNOWN · last " in row
    assert S.coverage_note(coverage).startswith("⚠️ Meta: opencode silent: silent since")
    plans, refused = S.delete_plan(["ses_probe01"], SESSIONS, progs, states)
    assert plans == [] and "UNKNOWN" in dict(refused)["ses_probe01"]


def test_a_named_program_is_shown_alone_with_no_unattributed_group(snapshot):
    meta = indexed(roots=ROOTS, opencode=SESSIONS)
    progs, rest, _, _ = snapshot(meta, ["[ap:PROGAA]"])
    assert [p.handle for p in progs] == [P] and rest == []


def test_coverage_note_ignores_not_offered_and_still_warns_on_antigravity_silent(snapshot):
    """D2.1 regression: typed 'not_offered' never warns in coverage_note; a real antigravity outage ('silent') still must."""
    from engine.meta import feeds as F
    from engine.meta.views import coverage_entry, coverage_state, format_coverage, is_not_offered, is_silent

    ok = coverage_entry("ok")
    # Pure coverage_note checks across all 'not_offered' reasons vs real outages
    for why in (
        None,
        "no Antigravity adapter on this Meta",
        "host predates antigravity_feed",
        "this store's keeper predates the antigravity feed",
    ):
        assert S.coverage_note({"claude": ok, "opencode": ok,
                                "antigravity": coverage_entry("not_offered", why=why), "workflowy": ok}) == ""

    silent = coverage_entry("silent", since=T0, why="ConnectionError: host down")
    assert S.coverage_note(
        {"claude": ok, "opencode": ok, "antigravity": silent, "workflowy": ok}
    ) == f"⚠️ Meta: antigravity {format_coverage(silent)}"

    # Real Meta + HostAntigravity + MemoryAntigravity end-to-end: predating host → no warning; host down → warns
    meta_old = indexed(roots=ROOTS, opencode=SESSIONS, busy={"ses_c1"})
    meta_old.feeds["antigravity"] = F.HostAntigravity(F.MemoryAntigravity(feed=False))
    meta_old.step(T0 + 5)
    _, _, _, cov_old = snapshot(meta_old)
    assert is_not_offered(cov_old["antigravity"]) and format_coverage(cov_old["antigravity"]).startswith("not offered:")
    assert S.coverage_note(cov_old) == ""

    meta_down = indexed(roots=ROOTS, opencode=SESSIONS, busy={"ses_c1"})
    host = F.MemoryAntigravity(feed=True)
    meta_down.feeds["antigravity"] = F.HostAntigravity(host)
    meta_down.step(T0 + 5)
    _, _, _, cov_ok = snapshot(meta_down)
    assert coverage_state(cov_ok["antigravity"]) == "ok" and S.coverage_note(cov_ok) == ""

    host.down = True
    meta_down.step(T0 + 10)
    _, _, _, cov_down = snapshot(meta_down)
    # Room's stale line is carried verbatim as the entry's why (oc_sessions._display_coverage), so it already opens
    # with "silent since …"; format_coverage's own state word prefixes that diagnostic sentence.
    assert is_silent(cov_down["antigravity"])
    assert format_coverage(cov_down["antigravity"]).startswith("silent: silent since ")
    assert S.coverage_note(cov_down).startswith("⚠️ Meta: antigravity silent: silent since ")


def test_delete_plan_accepts_attention_while_refusing_busy_waiting_and_unknown(snapshot):
    """P3 E2.1 / Leg B Proposal 4: an attention session's turn has ended, so --delete accepts it; busy, waiting and
    UNKNOWN stay refused."""
    meta = indexed(roots=ROOTS, opencode=SESSIONS)
    progs, _, states, _ = snapshot(meta)
    assert "attention" in S.DELETABLE
    plans, refused = S.delete_plan(["ses_probe01"], SESSIONS, progs, {**states, "ses_probe01": "attention"})
    assert [sid for sid, _, _ in plans] == ["ses_probe01"] and refused == []
    for held_state in ("busy", "waiting", "UNKNOWN"):
        plans, refused = S.delete_plan(["ses_probe01"], SESSIONS, progs, {**states, "ses_probe01": held_state})
        assert plans == [] and "busy, waiting or UNKNOWN" in dict(refused)["ses_probe01"]
