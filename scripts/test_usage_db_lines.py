"""Session lines (usage_db_lines): program shape, line, kind and component under rules l1, and their stored table."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_lines as L  # noqa: E402
from usage_db_store import connect  # noqa: E402

FULL, QUICK = "[ap:6MU3WV]", "[ap:LHWFF7]"
HOUR = 3600.0


def s(sid, title, *, program=FULL, kind="program", role="quick worker", row=None, parent=None, at=0.0, meta=None):
    return {"id": sid, "program_root": program, "program_kind": kind, "seat_role": role, "row_code": row,
            "parent_session": parent, "title": title, "metadata": json.dumps(meta or {}), "first_call": at,
            "last_call": at + 60}


def by_id(sessions):
    return {r["session_id"]: r for r in L.label(sessions)}


def conductor(sid="cond", program=FULL, quick=False, at=0.0):
    return s(sid, f"{program}-001 · PROGRAM · x", program=program, role="Conductor", row="CONDUCTOR", at=at,
             meta={"quick_program": quick})


def test_full_program_lines_from_declared_units_with_helpers_and_the_whole_program():
    got = by_id([
        conductor(),
        s("impl", "[ap:6MU3WV]-219 ▸ ⚡ quick worker · [ap:X2S49S] · IMPLEMENTER · U21 · Stage 0 · Leg 1",
          role="implementer", row="IMPL.primary", parent="cond"),
        s("help", "▸ ⚡ quick helper · [ap:RAZEIA] · helper · U99 measurement rig", role="helper",
          row="HELPER.Implementer", parent="impl"),
        s("base", "▸ seat · [ap:67D8LB] · RECON · Pre-pass · prompt authors", role="pre-pass / base", row="PREPASS.base",
          parent="cond"),
        s("ta", "▸ ⚡ quick worker · [ap:02TBTY] · TEST ANALYST · U21 A/B/repair + U24 stage 0", role="test analyst",
          row="ANALYST.test_analyst", parent="cond"),
        s("u24", "▸ ⚡ quick worker · [ap:92MMKI] · IMPLEMENTER · U24 · stage 0", role="implementer",
          row="IMPL.primary", parent="cond"),
        s("none", "▸ ⚡ quick worker · [ap:77X4AZ] · RECON · recon · CV-209 measured page-cost profile", role="RECON",
          row="RECON_FALLBACK", parent="cond"),
    ])
    assert got["cond"]["line"] == L.WHOLE and got["cond"]["kind"] == "conductor"
    assert got["base"]["line"] == L.WHOLE and got["base"]["line_basis"] == "pre-pass base: the whole program"
    assert (got["impl"]["line"], got["impl"]["kind"], got["impl"]["component"]) == ("U21", "implementation", "Leg 1")
    # A helper's own title (`U99`) is never read: it takes its parent's line, kind and component.
    assert (got["help"]["line"], got["help"]["kind"], got["help"]["component"]) == ("U21", "implementation", "Leg 1")
    assert got["help"]["line_basis"] == "helper: its parent's line"
    assert (got["ta"]["line"], got["ta"]["serves"]) == (L.SEVERAL, "U21,U24")
    assert got["none"]["line"] is None and got["none"]["line_basis"] == "unplaced: no unit named"
    assert {r["program_shape"] for r in got.values()} == {"full"}


def test_a_unit_named_only_in_passing_or_by_helpers_is_not_a_line():
    got = by_id([
        conductor(),
        s("w", "▸ ⚡ quick worker · [ap:JIUIQX] · QUICK · Fill · Waypoint 1 · shard 1 · U02 K11 U04", parent="cond"),
        s("h", "▸ ⚡ quick helper · [ap:8MS017] · helper · U04 consumer trace B", role="helper", parent="w"),
    ])
    assert got["w"]["line"] is None and got["w"]["line_basis"] == "unplaced: its units are not declared"
    assert got["h"]["line"] is None and got["h"]["line_basis"] == "helper: its parent is unplaced"


def test_units_are_canonical_and_a_bare_unit_takes_its_one_wave():
    assert L.units_named("[ap:ZN65YR]-071 ▸ x · [ap:U18ABC] · U8 · W2-U3 · U3a · 8c2fa560") == ["U03a", "U08", "W2-U03"]
    got = by_id([
        conductor(),
        s("a", "▸ ⚡ quick worker · [ap:AAAAAA] · IMPLEMENTER · W2-U5 · Leg 1", role="implementer", parent="cond"),
        s("b", "▸ ⚡ quick worker · [ap:BBBBBB] · TEST ANALYST · U5 evidence", role="test analyst", parent="cond"),
        s("c", "▸ ⚡ quick worker · [ap:CCCCCC] · IMPLEMENTER · W1-U3 · Leg 1", role="implementer", parent="cond"),
        s("d", "▸ ⚡ quick worker · [ap:DDDDDD] · IMPLEMENTER · W3-U3 · Leg 2", role="implementer", parent="cond"),
        s("e", "▸ ⚡ quick worker · [ap:EEEEEE] · RECON · recon · U3 evidence", role="RECON", parent="cond"),
    ])
    assert got["b"]["line"] == "W2-U05"
    assert got["e"]["line"] is None and got["e"]["line_basis"] == "unplaced: its unit is in several waves"


def test_kinds_components_and_the_remediation_marker():
    got = by_id([
        conductor(),
        s("rep", "▸ ⚡ quick worker · [ap:L3FQHB] · REMEDIATION · IMPLEMENTER · implementer · U18 Chain 1 r1",
          role="implementer", parent="cond"),
        s("foc", "▸ ⚡ quick worker · [ap:5TMZHB] · REMEDIATION · QUICK · Audit · U18 Chain 2 round 1 focused",
          parent="cond"),
        s("adj", "▸ ⚡ quick worker · [ap:TWYD3F] · QUICK · Audit 1 · U18 stage 0 · whole-unit · split", parent="cond"),
        s("fin", "▸ ⚡ quick worker · [ap:5D4CIE] · QUICK · Findings · U18 stage 0 20828b50", parent="cond"),
        s("pa", "▸ fork · [ap:7AE9M4] · PROMPT AUTHOR · implementer · U18 Chain 1 r1 · Y114YW fork",
          role="prompt author", row="PROMPT_AUTHOR", parent="cond"),
        s("fid", "▸ ⚡ quick worker · [ap:HMW0ZT] · CONSOLIDATION AUDITOR · Fidelity audit 1 · U18 FINAL rev 1",
          role="consolidation auditor", parent="cond"),
        s("odd", "Quick worker · socket XKICP0", parent="cond"),
    ])
    assert (got["rep"]["kind"], got["rep"]["component"]) == ("remediation", "Chain 1 · r1")
    assert (got["foc"]["kind"], got["foc"]["component"]) == ("remediation", "Chain 2 · r1")
    assert (got["adj"]["kind"], got["adj"]["component"], got["adj"]["kind_basis"]) == ("audit", "Audit 1", "title words")
    # An audit names its own piece or none: the target it reads (stage 0) is not its component.
    assert (got["fin"]["kind"], got["fin"]["component"]) == ("audit", None)
    assert (got["pa"]["kind"], got["pa"]["component"], got["pa"]["line"]) == ("authoring", "Chain 1 · r1", "U18")
    assert (got["fid"]["kind"], got["fid"]["component"]) == ("consolidation", "Fidelity audit 1")
    assert got["odd"]["kind"] == "unknown" and got["odd"]["line"] is None


def test_quick_programs_are_one_line_until_they_grow_past_both_bounds():
    small = [conductor("qc", QUICK, quick=True)] + [
        s(f"q{i}", f"▸ ⚡ quick worker · [ap:Q{i}AAAA] · QUICK · U06-A{i} verdict", program=QUICK, row="RESEARCH.experiment",
          parent="qc", at=i * HOUR) for i in range(1, 8)]
    got = by_id(small)          # seven workers, but within twelve hours: still quick, and `U06` is never read
    assert {(r["program_shape"], r["line"], r["launched_quick"]) for r in got.values()} == {("quick", QUICK, 1)}
    grown = small + [s("q9", "▸ ⚡ quick worker · [ap:Q9AAAA] · QUICK · later", program=QUICK, parent="qc", at=13 * HOUR)]
    got = by_id(grown)          # eight workers over thirteen hours: counts with the full programs, never one line
    assert {(r["program_shape"], r["launched_quick"]) for r in got.values()} == {("full", 1)}
    assert got["qc"]["line"] == L.WHOLE                    # its Conductor serves the whole program
    assert (got["q1"]["line"], got["q1"]["line_basis"]) == (None, "unplaced: launched quick, no line stamped or named")


def test_a_grown_quick_program_takes_each_sessions_line_from_meta():
    """M2 (spec [ap:VXED27] §25): the "launched quick, grown: one line" fallback is gone. A session whose start stamped
    its line (engine.meta.vocab) takes the line Meta answers for it (a later follow-up's), else its stamp; any other
    takes Meta's line (its socket's title); a quick program's `U06` is never one of its units."""
    grown = [conductor("qc", QUICK, quick=True)] + [
        s(f"q{i}", f"▸ ⚡ quick worker · [ap:Q{i}AAAA] · QUICK · U06-A{i} verdict", program=QUICK,
          row="RESEARCH.experiment", parent="qc", at=i * HOUR) for i in range(1, 9)] + [
        s("st", "▸ ⚡ quick worker · [ap:STAAAA] · QUICK · later", program=QUICK, parent="qc", at=13 * HOUR,
          meta={"line": "line B"})]
    alone = {r["session_id"]: r for r in L.label(grown)}               # Meta unanswered: the stamp itself
    assert (alone["st"]["line"], alone["st"]["line_basis"]) == ("line B", "stamped at its start")
    got = {r["session_id"]: r for r in L.label(grown, {"q1": "line A", "st": "line C", "qc": "not the Conductor's"})}
    assert {r["program_shape"] for r in got.values()} == {"full"} and got["qc"]["line"] == L.WHOLE
    assert (got["q1"]["line"], got["q1"]["line_basis"]) == ("line A", "Meta's line")
    assert (got["st"]["line"], got["st"]["line_basis"]) == ("line C", "stamped: Meta's line")
    assert got["q2"]["line"] is None
    assert "launched quick, grown: one line" not in {r["line_basis"] for r in got.values()}


def test_a_stamped_line_wins_over_a_declared_unit_in_a_full_program():
    got = by_id([conductor(),
                 s("impl", "▸ ⚡ quick worker · [ap:X2S49S] · IMPLEMENTER · U21 · Leg 1", role="implementer",
                   parent="cond"),
                 s("new", "▸ ⚡ quick worker · [ap:X3S49S] · IMPLEMENTER · U21 · Leg 2", role="implementer",
                   parent="cond", meta={"line": "U21 the write side"})])
    assert (got["impl"]["line"], got["impl"]["line_basis"]) == ("U21", "title: one declared unit")   # history
    assert (got["new"]["line"], got["new"]["line_basis"]) == ("U21 the write side", "stamped at its start")


def test_one_session_programs_and_no_program():
    got = by_id([s("j", "Quick job · x", program="job:manager-label:255:[ap:CZB11L]", kind="job"),
                 s("m", "Manager", program="manager:cc-1", kind="manager", role="Manager"),
                 s("n", "probe", program=None, kind=None, role="unknown")])
    assert (got["j"]["program_shape"], got["j"]["line"]) == ("job", "job:manager-label:255:[ap:CZB11L]")
    assert (got["m"]["program_shape"], got["m"]["line"], got["m"]["kind"]) == ("manager", "manager:cc-1", "manager")
    assert (got["n"]["program_shape"], got["n"]["line"], got["n"]["line_basis"]) == ("none", None, "no program")


def _seed(db):
    db.execute("INSERT INTO programs(id, name, kind) VALUES (?, 'CV', 'program')", (FULL,))
    for sid, role, row, parent, title in (
            ("cond", "Conductor", "CONDUCTOR", None, "[ap:6MU3WV]-001 · PROGRAM · x"),
            ("impl", "implementer", "IMPL.primary", "cond", "▸ ⚡ quick worker · [ap:X2S49S] · IMPLEMENTER · U21 · Leg 1")):
        db.execute("INSERT INTO sessions(id, program_root, seat_role, stamp_row, parent_session, title, first_call, "
                   "last_call) VALUES (?,?,?,?,?,?,?,?)", (sid, FULL, role, row, parent, title, 100.0, 200.0))
        db.execute("INSERT INTO calls(id, session_id, timestamp, input_uncached, cache_read, cache_write, output, "
                   "model_start, model_end) VALUES (?,?,?,?,?,?,?,?,?)", (f"c-{sid}", sid, 150.0, 1, 100, 10, 5, 140.0, 150.0))


def test_label_lines_stores_only_changes_and_removes_gone_sessions(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    _seed(db)
    first = L.label_lines(db)
    assert (first["sessions"], first["changed"], first["removed"]) == (2, 2, 0)
    stored = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
    assert stored["impl"]["line"] == "U21" and stored["impl"]["rules"] == L.LINES_VERSION
    stamped = stored["impl"]["labelled_at"]
    again = L.label_lines(db)        # the same ledger gives the same labels: nothing rewritten
    assert (again["changed"], again["removed"]) == (0, 0)
    assert db.execute("SELECT labelled_at FROM session_lines WHERE session_id='impl'").fetchone()[0] == stamped
    db.execute("DELETE FROM sessions WHERE id='impl'")
    assert L.label_lines(db)["removed"] == 1
    assert L.label_lines(db, dry_run=True)["dry_run"] is True


def test_label_lines_takes_each_sessions_line_from_meta(tmp_path):
    """label_lines asks Meta once (oc_meta.lines: one batch read of its index), through the real Meta on in-memory
    adapters; a session its own title cannot place takes Meta's line. With Meta unreadable (the live one is never
    opened in a test) it guesses nothing."""
    from test_engine_meta import QUICK_NOTE, meta_indexed
    db = connect(tmp_path / "usage.sqlite")
    _seed(db)
    db.execute("INSERT INTO sessions(id, program_root, seat_role, parent_session, title, first_call, last_call) "
               "VALUES ('ses_w', ?, 'quick worker', 'cond', '▸ ⚡ quick worker · [ap:W2S49S] · QUICK · shard', 100.0, "
               "200.0)", (FULL,))
    meta = meta_indexed(roots={FULL: {"name": f"{FULL} Demo #prog", "note": QUICK_NOTE, "registry": []}},
                        opencode=[{"id": "ses_w", "title": "w", "time": {"created": 1.8e12, "updated": 1.8e12},
                                   "metadata": {"program": FULL, "kind": "seat", "socket": "[ap:W2S49S]",
                                                "line": "shard line"}}])
    receipt = L.label_lines(db, meta=meta)
    stored = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
    assert receipt["meta_lines"] == 1 and (stored["ses_w"]["line"], stored["ses_w"]["line_basis"]) == (
        "shard line", "Meta's line")
    assert stored["impl"]["line"] == "U21"                              # its declared unit, as before
    assert L.label_lines(db, dry_run=True)["meta_lines"] == 0           # Meta unreadable: nothing guessed


def test_coverage_reads_tokens_by_shape_basis_and_line(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    _seed(db)
    L.label_lines(db)
    result = L.coverage(db, FULL)
    assert result["tokens"] == 232
    assert {r["line_basis"]: r["tokens"] for r in result["full_line_basis"]} == {
        "conductor: the whole program": 116, "title: one declared unit": 116}
    line = next(e for e in result["lines"] if e["line"] == "U21")
    assert (line["sessions"], line["first_at"], line["last_at"]) == (1, 140.0, 150.0)
    assert line["components"][0]["component"] == "Leg 1"
    text = L.render_coverage(result, {"rules": "l1", "sessions": 2, "changed": 0})
    assert "**U21**" in text and "title: one declared unit" in text


def test_coverage_merges_a_component_placed_by_two_rules(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    _seed(db)
    db.execute("INSERT INTO sessions(id, program_root, seat_role, stamp_row, parent_session, title, first_call, last_call) "
               "VALUES ('help', ?, 'helper', 'HELPER.Implementer', 'impl', '▸ ⚡ quick helper · [ap:RAZEIA] · helper · rig', "
               "160.0, 170.0)", (FULL,))
    db.execute("INSERT INTO calls(id, session_id, timestamp, input_uncached, cache_read, cache_write, output, model_start, "
               "model_end) VALUES ('c-help', 'help', 170.0, 1, 100, 10, 5, 160.0, 170.0)")
    L.label_lines(db)
    line = next(e for e in L.coverage(db, FULL)["lines"] if e["line"] == "U21")
    assert [(c["kind"], c["component"], c["sessions"], c["tokens"], c["first_at"], c["last_at"])
            for c in line["components"]] == [("implementation", "Leg 1", 2, 232, 140.0, 170.0)]
