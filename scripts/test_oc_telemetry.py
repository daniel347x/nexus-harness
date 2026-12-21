"""oc_telemetry: the rules and the golden sessions of the feasibility study [ap:9J9VCU], offline.

The golden sessions are frozen under fixtures/telemetry/ in compact step form (one gzipped JSON per session). Room
supplies roles, stamps and delivered carry messages; the session steps are classified without any live database.
"""
import ast
import gzip
import json
import re
import sys
from pathlib import Path

import pytest

import oc_telemetry as T
from engine.purge.schema import ensure as ensure_purge
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "telemetry"
GOLDEN = {   # sid → why it is frozen
    "ses_eae1fc423ffeFmtv1Wa6KXIkeL": "MCI N07 Cont15: the hand audit (157,171 / 185,576); a mid-implementation report",
    "ses_eac38000affeSFv3D0cwcrXZ0Y": "MCI N07 Leg 6: 50,264 / 57,192, a shell-parsed first read; unit from its job",
    "cc-26927f06-595a-43ba-96aa-c1e0b7145e63": "Opus U01 (Claude): 91,259 / 258,753; the awk 'NR>=…' non-redirect",
    "ses_eb1ad5175ffeKqOFhVnJxF3IFB": "MCI N05 leg 1: no edit, then three STOP follow-ups",
    "ses_ead29a579ffeikSwkuC55ESien": "report-bloat doctrine implementer: Workflowy-only job, the target rule",
    "ses_ead9c070cffe5Pr1YDOY67Pzeo": "Beacon U01 leg 1 (creates SymbolRegister · U01 under the socket)",
    "ses_ead773012ffeNX2r0iEVA3ijok": "Beacon U01 #2",
    "ses_ead584896ffevHHQvMO7oWlBnT": "Beacon U01 #3: its first report write is to leg 1's register",
    "ses_eb2048a54ffeCRflVs18nep52l": "UED2ON U01: a working note before the edit; report pieces mid-implementation",
    "ses_eaa0ca97fffeyEejjhLI36xMqn": "Beacon U04 Leg 2: empty glob is not source; #5 55,850 is the first source read",
    "ses_eab33eef3ffenJ5Mrd1iEo2t1G": "Beacon U03 Leg 3: guarded Python source windows read as source",
    "ses_eaa4b98d1ffeT2vrs2ei8flNji": "MCI CUT-2A: timeout git grep REV -- . reads code, not a filename listing",
}
META_KEYS = ("sid", "backend", "title", "agent", "model", "program", "socket", "created", "updated")
LATER = 4_000_000_000_000   # 'now' far after every fixture: nothing is live


GOLDEN_STAMPS = {
    "ses_eae1fc423ffeFmtv1Wa6KXIkeL": {"line": "N07", "row": "IMPL.primary"},
    "ses_eac38000affeSFv3D0cwcrXZ0Y": {"line": "N07", "leg": 6, "row": "IMPL.primary"},
    "cc-26927f06-595a-43ba-96aa-c1e0b7145e63": {"line": "U01", "row": "IMPL.primary"},
    "ses_eb1ad5175ffeKqOFhVnJxF3IFB": {"row": "IMPL.primary"},
    "ses_ead29a579ffeikSwkuC55ESien": {"row": "IMPL.primary"},
    "ses_ead9c070cffe5Pr1YDOY67Pzeo": {"row": "IMPL.primary"},
    "ses_ead773012ffeNX2r0iEVA3ijok": {"row": "IMPL.primary"},
    "ses_ead584896ffevHHQvMO7oWlBnT": {"row": "IMPL.primary"},
    "ses_eb2048a54ffeCRflVs18nep52l": {"row": "IMPL.primary"},
    "ses_eaa0ca97fffeyEejjhLI36xMqn": {"row": "IMPL.primary"},
    "ses_eab33eef3ffenJ5Mrd1iEo2t1G": {"row": "IMPL.primary"},
    "ses_eaa4b98d1ffeT2vrs2ei8flNji": {"row": "IMPL.primary"},
}


def load_fixture(sid):
    with gzip.open(FIXTURES / f"{sid}.json.gz", "rt", encoding="utf-8") as f:
        d = json.load(f)
    session = {**d["session"], **GOLDEN_STAMPS.get(sid, {})}
    steps = d["steps"]
    # Room delivers a follow-up as a `carry` message whose native_id matches the transcript's user message id.
    messages = [{"native_id": st.get("id"), "kind": "carry"} for st in steps
                if st["k"] == "user" and isinstance(st.get("text"), str)
                and st["text"].startswith("FOLLOW-UP from your conductor")]
    if messages:
        session["messages"] = messages
    return session, steps


def classify(*sids):
    loaded = sorted((load_fixture(s) for s in sids), key=lambda x: (x[0]["created"], x[0]["sid"]))
    res = T.classify_all(loaded, {s for s in sids}, now_ms=LATER)
    return res


def segs(res, sid):
    return [r for r in res["segments"] if r["sid"] == sid]


def bd(rec, key):
    p = rec["boundaries"][key]
    return (p["idx"], p["tokens"]) if p else None


# ------------------------------------------------------------------------------------------------ golden sessions


def test_n07_cont15_reproduces_the_hand_audit():
    res = classify("ses_eae1fc423ffeFmtv1Wa6KXIkeL")
    s1, s2, s3 = segs(res, "ses_eae1fc423ffeFmtv1Wa6KXIkeL")
    assert bd(s1, "first_source_read") == (6, 157_171)
    assert bd(s1, "first_edit") == (10, 185_576)
    assert bd(s1, "first_report_write") == (58, 266_924)
    assert s1["startup_tokens"] == 157_171 and s1["flags"] == []
    assert s1["line"].startswith("N07 · ses_eae1fc423 · Sol Fast · fresh · start-up 157 KT · edit@186 KT")
    # the follow-up carries context: never start-up; its provisional Ledger capture mid-implementation is flagged and
    # finalization is placed after the last file edit
    assert s2["kind"] == "follow_up" and s2["startup_tokens"] is None and s2["carried_tokens"] == 274_216
    assert "carried 274 KT" in s2["line"]
    assert [f["code"] for f in s2["flags"]] == ["report_before_last_edit"]
    assert bd(s2, "first_report_write") == (221, 413_511)
    assert bd(s3, "first_edit") == (242, 442_512)


def test_n07_leg6_shell_read_is_flagged_and_unit_comes_from_the_job():
    res = classify("ses_eae1fc423ffeFmtv1Wa6KXIkeL", "ses_eac38000affeSFv3D0cwcrXZ0Y")
    (leg6,) = segs(res, "ses_eac38000affeSFv3D0cwcrXZ0Y")
    assert bd(leg6, "first_source_read") == (4, 50_264)
    assert bd(leg6, "first_edit") == (5, 57_192)
    assert leg6["boundaries"]["first_source_read"]["via"] == "shell (parsed)"
    assert {f["code"] for f in leg6["flags"]} == {"b1_shell"}
    assert bd(leg6, "first_report_write") == (159, 473_897)
    assert leg6["job_root"] == "[ap:DZA9UW]" and leg6["unit"] == "N07" and leg6["label"] == "Leg 6"
    assert leg6["role_source"] == "room row"
    assert leg6["line"] == ("N07 · ses_eac38000a · Sol Fast · Leg 6 · start-up 50.3 KT · edit@57.2 KT · "
                            "report@474 KT · end 481 KT · 0/0/107/3 min · ⚑1")


def test_opus_u01_claude_and_the_awk_non_redirect():
    sid = "cc-26927f06-595a-43ba-96aa-c1e0b7145e63"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_source_read") == (8, 91_259)
    assert bd(r, "first_edit") == (40, 258_753)   # the first rule put it at #24: `awk 'NR>=4990'` read as a redirect
    assert r["flags"] == [] and r["backend"] == "claude" and r["model_label"] == "Opus" and r["unit"] == "U01"


def test_n05_stop_follow_ups_have_no_implementation():
    sid = "ses_eb1ad5175ffeKqOFhVnJxF3IFB"
    rs = segs(classify(sid), sid)
    assert len(rs) == 4 and [r["kind"] for r in rs] == ["fresh", "follow_up", "follow_up", "follow_up"]
    assert bd(rs[0], "first_source_read") == (15, 157_676)   # the fresh run's first Workflowy work is its first edit
    for r in rs[1:]:
        assert r["boundaries"]["first_edit"] is None
        assert r["phases"]["implementation"] is None
        assert r["boundaries"]["first_report_write"] is not None
        assert "no_edit" in [n["code"] for n in r["notes"]]
        assert "(no edit)" in r["line"]
    assert rs[3]["boundaries"]["first_source_read"] is None
    assert bd(rs[0], "first_report_write")[0] == 35


def test_doctrine_implementer_reports_by_target_not_keywords():
    sid = "ses_ead29a579ffeikSwkuC55ESien"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_edit") == (7, 42_302)     # a new Toolkit page: real Workflowy work, not a report
    assert r["boundaries"]["first_edit"]["category"] == "wf-work"
    assert bd(r, "first_report_write")[0] == 49
    # editing pages ABOUT Results and PARTIALs is work: a keyword rule found 24 false report writes here
    assert r["calls"].get("report", 0) <= 6 and r["calls"]["wf-work"] > 20
    assert r["role"] == "IMPLEMENTER" and r["unit"] is None


def test_earlier_legs_children_are_own_report_targets():
    family = ("ses_ead9c070cffe5Pr1YDOY67Pzeo", "ses_ead773012ffeNX2r0iEVA3ijok", "ses_ead584896ffevHHQvMO7oWlBnT")
    res = classify(*family)
    (leg3,) = segs(res, family[2])
    # SymbolRegister · U01 [ap:GGBJOI] was created by leg 1 under the socket: leg 3's register edit is report writing
    assert bd(leg3, "first_report_write") == (147, 343_704)
    assert leg3["boundaries"]["first_report_write"]["what"] == "node.edit [ap:GGBJOI] (own)"
    assert [f["code"] for f in leg3["flags"]] == ["report_before_last_edit"]
    # alone, the leg's own capture under its socket is report writing; the earlier leg's register edit is not known
    (alone,) = segs(classify(family[2]), family[2])
    assert bd(alone, "first_report_write") == (151, 353_010)
    assert alone["boundaries"]["first_report_write"]["what"] == "anchor.point.capture [ap:3HHUXF] (own)"


def test_ued2on_working_note_and_mid_implementation_report():
    sid = "ses_eb2048a54ffeCRflVs18nep52l"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_source_read") == (6, 51_316)
    assert bd(r, "first_edit") == (11, 91_716)        # the socket's working test table at #10 is not the first edit
    assert bd(r, "first_report_write") == (35, 137_061)
    assert [f["code"] for f in r["flags"]] == ["report_before_last_edit"]


def test_u04_leg2_empty_glob_is_not_source():
    sid = "ses_eaa0ca97fffeyEejjhLI36xMqn"
    session, steps = load_fixture(sid)
    glob = next(c for s in steps if s["i"] == 4 for c in s["calls"] if c["tool"] == "glob")
    assert glob["read_result"] == "empty" and T.base_category(glob)[0] == "probe"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_source_read") == (5, 55_850)
    assert bd(r, "first_edit") == (6, 72_527)
    assert r["flags"] == []


def test_u03_leg3_guarded_python_windows_are_classified_as_source_reads():
    sid = "ses_eab33eef3ffenJ5Mrd1iEo2t1G"
    session, steps = load_fixture(sid)
    calls = [c for s in steps if s["i"] == 6 for c in s["calls"]]
    windows = next(c for c in calls if "read_text" in c.get("cmd", ""))
    # The actual result was the oversized-output stub (plus a source tail), not the full 74 KB source dump.
    assert windows["out_len"] < 3000 and T.base_category(windows)[0] == "src-read?"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_edit") == (5, 52_578)
    assert r["boundaries"]["first_source_read"]["via"] == "= first edit"
    assert [n["code"] for n in r["notes"]] == ["no_read_before_edit"]


def test_cut2a_timeout_git_grep_uses_observed_source_lines_not_argv_filenames():
    sid = "ses_eaa4b98d1ffeT2vrs2ei8flNji"
    (session, steps) = load_fixture(sid)
    grep = next(c for s in steps if s["i"] == 21 for c in s["calls"] if c["tool"] == "shell")
    assert "timeout 30s git grep" in grep["cmd"] and grep["shown_paths"]
    assert T.base_category(grep)[0] == "src-read?"
    first = segs(classify(sid), sid)[0]
    assert bd(first, "first_edit") == (19, 143_336)
    assert first["boundaries"]["first_source_read"]["via"] == "= first edit"
    assert [n["code"] for n in first["notes"]] == ["no_read_before_edit"]


def test_record_keys_are_stable():
    sid = "ses_eae1fc423ffeFmtv1Wa6KXIkeL"
    r = segs(classify(sid), sid)[0]
    assert set(r) == {"key", "sid", "sid_short", "backend", "program", "program_kind", "unit", "role", "role_source",
                      "agent", "model", "model_label", "title", "socket", "job_root", "segment", "kind", "label",
                      "live", "start", "end", "carried_tokens", "startup_tokens", "boundaries", "phases", "prep_gap",
                      "growth_by_activity", "calls", "helpers", "largest", "flags", "notes", "line"}
    assert set(r["boundaries"]) == {"first_source_read", "first_edit", "first_report_write", "prep_start"}
    assert set(r["phases"]) == {"loading", "recon", "implementation", "finalization"}
    assert set(r["boundaries"]["first_edit"]) == {"idx", "t", "tokens", "category", "what", "via"}
    roll = T.rollup([r])
    assert roll["startup_tokens_fresh"]["median"] == 157_171 and roll["segments"] == 1


def _insert_room_session(store, sid, **cols):
    row = {"id": sid, "engine": "opencode", "role": "worker", "holds_seat": 0, "covered_seq": 0,
           "close_on_done": 0, **cols}
    names = list(row)
    with store.write("state") as tx:
        tx.execute(f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                   tuple(row[k] for k in names))


def test_room_inventory_program_socket_get_resolve_and_unread():
    """M6: telemetry's program sessions are Room members, read by id; a session stamping another program stays there;
    unread is explicit and pane_program opens its problems with it."""
    store = Store.memory()
    ensure_state(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session reads purges by PK.
    ensure_purge(store)
    try:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs (id, kind) VALUES ('[ap:AAAAAA]', 'full')")
        _insert_room_session(store, "ses_w1", program="[ap:AAAAAA]", socket="[ap:SOCK01]", row="IMPL.primary",
                             started_at=10.0, label="worker")
        _insert_room_session(store, "cc-1", engine="claude", role="implementer", program="[ap:AAAAAA]",
                             socket="[ap:SOCK01]", started_at=5.0, label="a Claude worker")
        _insert_room_session(store, "ses_stray", program="[ap:OTHER1]", socket="[ap:SOCK02]", row="IMPL.primary",
                             started_at=3.0, label="[ap:AAAAAA]-009 · stray")
        inv = T.Inventory(room=Room.over(store))
        try:
            prog = inv.program("[ap:AAAAAA]")
            assert [s["sid"] for s in prog] == ["cc-1", "ses_w1"]
            assert {s["sid"]: s["program_kind"] for s in prog} == {"cc-1": "full", "ses_w1": "full"}
            assert inv.program_kind("[ap:AAAAAA]") == "full"
            assert [s["sid"] for s in inv.by_socket({"[ap:SOCK01]"})] == ["cc-1", "ses_w1"]
            assert inv.by_socket({"0123abcd"}) == []
            one = inv.get("ses_w1")
            assert (one["title"], one["row"], one["role"], one["program"]) == (
                "worker", "IMPL.primary", "worker", "[ap:AAAAAA]")
            assert one["live"] is False and one["created"] == 10_000 and one["updated"] == 10_000
            assert inv.get("missing") is None
            assert inv.resolve("ses_w")["sid"] == "ses_w1"
            with pytest.raises(SystemExit):
                inv.resolve("missing-prefix")
            inv.unread.add("[ap:AAAAAA]")
            assert T.unread_problem(inv, "[ap:AAAAAA]") == [
                {"sid": "[ap:AAAAAA]", "error": "Room could not answer this program whole"}]
            assert T.unread_problem(inv, "[ap:BBBBBB]") == []
        finally:
            inv.close()
    finally:
        store.close()


def test_room_inventory_program_kind_errors_and_strict_reply_shapes():
    class StrictRoom:
        def __init__(self, kind_reply=None, born_reply=None):
            self.kind_reply = kind_reply
            self.born_reply = born_reply

        def program_kind(self, handle):
            return self.kind_reply

        def sessions_born(self, since, until, limit=200, cursor=None):
            return self.born_reply

    def err(code, message):
        return {"ok": False, "code": code, "message": message, "as_of": 1800000000.0, "data": None,
                "items": None, "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}

    for code in ("not_recorded", "no_program", "not_found"):
        assert T.Inventory(room=StrictRoom(kind_reply=err(code, "x"))).program_kind("[ap:AAAAAA]") == "not recorded"
    with pytest.raises(RuntimeError, match="bad answer"):
        T.Inventory(room=StrictRoom(kind_reply=err("boom", "bad answer"))).program_kind("[ap:AAAAAA]")
    malformed = {"ok": True, "items": None, "has_more": False, "next_cursor": None, "data": None, "error": None}
    with pytest.raises(RuntimeError, match="malformed items"):
        T.Inventory(room=StrictRoom(born_reply=malformed)).all_sessions()
    paged = {"ok": True, "items": [{"id": "a"}], "has_more": True, "next_cursor": None, "data": None, "error": None}
    with pytest.raises(RuntimeError, match="has_more=True without next_cursor"):
        T.Inventory(room=StrictRoom(born_reply=paged)).all_sessions()


# ------------------------------------------------------------------------------------------------ the pane's rows


def test_pane_row_text_is_the_cli_line_without_its_identity_and_a_short_boundary_chain():
    sid = "ses_eac38000affeSFv3D0cwcrXZ0Y"
    (leg6,) = segs(classify("ses_eae1fc423ffeFmtv1Wa6KXIkeL", sid), sid)
    full, short = T.pane_texts(leg6)
    assert full == leg6["line"].split(" · ", 4)[4]          # unit · sid · model · label are the row's own
    assert full == "start-up 50.3 KT · edit@57.2 KT · report@474 KT · end 481 KT · 0/0/107/3 min · ⚑1"
    # Each stretch's minutes beside the moment that ended it, every bracket kept (the row wraps rather than cut one).
    assert short == "50.3 (0) → 57.2 (0) → 474 (107) → 481 KT (3 min) ⚑1" == T.pane_chain(leg6)
    s1, s2, _s3 = segs(classify("ses_eae1fc423ffeFmtv1Wa6KXIkeL"), "ses_eae1fc423ffeFmtv1Wa6KXIkeL")
    # A follow-up run: the long form keeps the CLI's carried/src@ fields; its row line is the same chain as a fresh
    # run's, its own moments, the first bracket from the follow-up's arrival to its first source read: no "carried".
    assert T.pane_texts(s2)[0] == s2["line"].split(" · ", 4)[4] and T.pane_texts(s2)[0].startswith("carried 274 KT · src@")
    loading = T.minutes(s2["phases"]["loading"]["ms"])
    assert T.pane_texts(s2)[1].startswith(f"281 ({loading}) → ") and "carried" not in T.pane_texts(s2)[1]
    n05 = segs(classify("ses_eb1ad5175ffeKqOFhVnJxF3IFB"), "ses_eb1ad5175ffeKqOFhVnJxF3IFB")[0]
    assert T.pane_texts(n05)[0] == "start-up 158 KT · edit@158 KT · report@272 KT · end 285 KT · 2/0/7/3 min · ⚑0"
    assert T.pane_texts(n05)[1] == "158 (2) → 158 (0) → 272 (7) → 285 KT (3 min) ⚑0"


def test_pane_chain_keeps_each_phase_in_its_own_column_even_when_its_closing_moment_never_came():
    # Read code at 62 KT, never edited or reported: the 11 reading minutes stay in the reading column, under the dash.
    seg = {"boundaries": {"first_source_read": {"t": 1_000_000, "tokens": 62_000}}, "t_start": 990_000, "tokens_start": 30_000,
           "t_end": 1_660_000, "tokens_end": 186_000}
    r = {"boundaries": seg["boundaries"], "phases": T.phases(seg), "end": {"tokens": 186_000}, "kind": "fresh",
         "carried_tokens": None, "flags": [{"code": "x", "text": "y"}]}
    assert T.pane_chain(r) == "62.0 (0) → — (11 min) → — → 186 KT ⚑1"
    # Live, editing, no report yet: the editing minutes are in the editing column, not under the last reply.
    seg = {"boundaries": {"first_source_read": {"t": 1_000_000, "tokens": 343_000},
                          "first_edit": {"t": 1_180_000, "tokens": 376_000}},
           "t_start": 990_000, "tokens_start": 339_000, "t_end": 1_660_000, "tokens_end": 419_000}
    r = {"boundaries": seg["boundaries"], "phases": T.phases(seg), "end": {"tokens": 419_000}, "kind": "follow_up",
         "carried_tokens": 339_000, "flags": []}
    assert T.pane_chain(r) == "343 (0) → 376 (3) → — (8 min) → 419 KT ⚑0"
    # The same run while it is still going: the growing context moves into the running (editing) column, in parentheses
    # with its minutes so far, and the end column is a dash.
    assert T.pane_chain(r, live=True) == "343 (0) → 376 (3) → (419 KT, 8 min) → — ⚑0"


def test_session_is_live_reads_only_room_process_fields_and_pane_entry_marks_last_segment():
    # [ap:40QKKD] rev 5 §2.1/§2.2: close_requested_at retired; session_is_live requires live_state='running'.
    assert T.session_is_live({"live_state": "stopped", "process": "alive"}) is False
    assert T.session_is_live({"live_state": "running", "process": "gone"}) is False
    assert T.session_is_live({"live_state": "running", "process": "alive"}) is True
    assert T.session_is_live({"live_state": "running", "process": "not known", "turn": "running"}) is True
    assert T.session_is_live({"live_state": "running", "process": "not known", "shows": "running"}) is True
    assert T.session_is_live({}) is False
    seg = {"boundaries": {"first_source_read": {"t": 1_000_000, "tokens": 62_000}}, "t_start": 990_000,
           "tokens_start": 30_000, "t_end": 1_660_000, "tokens_end": 186_000}
    r = {"boundaries": seg["boundaries"], "phases": T.phases(seg), "end": {"tokens": 186_000}, "kind": "fresh",
         "carried_tokens": None, "flags": []}
    assert T.pane_chain(r, live=True) == "62.0 (0) → (186 KT, 11 min) → — → — ⚑0"


def test_pane_entry_flags_live_and_role_free_facts_for_other_roles():
    sid = "ses_eae1fc423ffeFmtv1Wa6KXIkeL"
    session, steps = load_fixture(sid)
    recs = segs(classify(sid), sid)
    e = T.pane_entry(session, "IMPLEMENTER", "room row", recs, True)
    assert [x["key"] for x in e["segments"]] == [r["key"] for r in recs] and e["phases"] and e["unit"] == "N07"
    assert e["segments"][1]["flags"] == [f["text"] for f in recs[1]["flags"]] and e["segments"][1]["line"].startswith("+1 follow-up · carried")
    assert e["segments"][0]["line"].startswith("fresh · start-up 157 KT")
    assert not any(x["live"] for x in e["segments"])
    # [ap:40QKKD] rev 5 §2.1/§2.2: session_is_live requires live_state='running' beside process='alive'.
    live_session = {**session, "live_state": "running", "process": "alive"}
    live = T.pane_entry(live_session, "IMPLEMENTER", "room row", recs, True)["segments"]
    assert live[-1]["live"] is True and [x["live"] for x in live] == [False] * (len(live) - 1) + [True]
    assert live[-1]["short"] == live[-1]["shortLive"]
    # Another role: the same segments and keys, context at the first and last response and the wall clock only.
    basic = T.basic_records(session, steps)
    assert [b["key"] for b in basic] == [r["key"] for r in recs]
    assert [(b["start"]["tokens"], b["end"]["tokens"]) for b in basic] == [(r["start"]["tokens"], r["end"]["tokens"]) for r in recs]
    b = T.pane_entry(session, "HELPER", "listed", basic, False)
    assert b["segments"][0]["full"] == b["segments"][0]["short"] and re.fullmatch(r"context [\d.]+ → [\d.]+ KT · \d+ min", b["segments"][0]["full"])
    assert b["segments"][1]["full"] == b["segments"][1]["short"] and b["segments"][1]["full"].startswith("context 274 → ")
    assert b["segments"][1]["line"].startswith("+1 follow-up · context 274 → ")      # the detail still names the run
    assert "boundaries" not in b["segments"][0] and not b["phases"]
    assert T.pane_texts({"label": "fresh", "kind": "fresh", "start": {"t": 1, "tokens": None}, "end": {"t": 2, "tokens": None}}) == (None, None)
    assert T.segment_bounds([]) == [] and T.basic_records(session, []) == []


def test_entries_of_gives_an_unsupported_target_role_free_facts_never_phases():
    sid = "ses_eae1fc423ffeFmtv1Wa6KXIkeL"
    session, steps = load_fixture(sid)
    helper = {**session, "role": "helper"}
    res = T.classify_all([(helper, steps)], {sid}, now_ms=LATER)
    assert res["segments"] == [] and res["unsupported"][0]["role"] == "HELPER"
    e = T.entries_of(res, {sid: helper}, {sid: steps})[sid]
    assert e["role"] == "HELPER" and not e["phases"] and e["segments"][0]["full"].startswith("context ")


# ------------------------------------------------------------------------------------------------ the rules


def fork_steps(sid):
    """Copied base (itself a fork), then this fork and a genuine later follow-up; indexes stay transcript-relative."""
    return [
        {"i": 0, "id": "m0", "k": "user", "t": 1_000, "text": "base start"},
        {"i": 1, "id": "m1", "k": "assistant", "t": 2_000, "occ": 38_010, "calls": []},
        {"i": 2, "id": "m2", "k": "user", "t": 3_000, "text": "You are a FORK (session cc-ancestor) of cc-base"},
        {"i": 3, "id": "m3", "k": "assistant", "t": 4_000, "occ": 335_800, "calls": []},
        {"i": 4, "id": "m4", "k": "user", "t": 9_000_000, "text": f"You are a FORK (session {sid}) of cc-ancestor"},
        {"i": 5, "id": "m5", "k": "assistant", "t": 9_001_000, "occ": 336_499, "calls": []},
        {"i": 6, "id": "m6", "k": "assistant", "t": 9_660_000, "occ": 621_558, "calls": []},
        {"i": 7, "id": "m7", "k": "user", "t": 10_000_000, "text": "FOLLOW-UP from your conductor: another job"},
        {"i": 8, "id": "m8", "k": "assistant", "t": 10_060_000, "occ": 630_000, "calls": []},
    ]


@pytest.mark.parametrize("provenance", [
    {"fork_created_at": 8_999.0},
    {"forked_from": "cc-ancestor", "created": 8_999_000},
])
def test_fork_starts_at_its_typed_launch_boundary_not_prompt_prose(provenance):
    s = {"sid": "cc-self", "backend": "claude", "title": "Retitled fork", "row": "PROMPT_AUTHOR", **provenance,
         "messages": [{"native_id": "m7", "kind": "carry"}]}
    steps = fork_steps(s["sid"])
    steps[4]["text"] = "Reworded fork launch prompt."
    first, later = T.basic_records(s, steps)
    assert first["start"] == {"idx": 4, "t": 9_000_000, "tokens": 336_499}
    assert first["end"]["tokens"] == 621_558
    assert T.pane_texts(first) == ("context 336 → 622 KT · 11 min",) * 2
    assert later["kind"] == "follow_up" and later["start"]["idx"] == 7
    assert len(steps) == 9 and steps[0]["i"] == 0  # no mutation or renumbering
    # Without typed fork provenance, prompt wording alone never drops earlier steps.
    bare = {"sid": "cc-self", "backend": "claude", "title": ""}
    assert T.basic_records(bare, fork_steps("cc-self"))[0]["start"]["idx"] == 0


@pytest.mark.parametrize("backend,provenance", [
    ("claude", {"fork_created_at": 9_000.0}),
    ("claude", {"forked_from": "cc-base"}),
    ("claude", {"forked_from": "cc-base", "created": 9_000_000}),
    ("opencode", {"kind": "seat", "forked_from": "ses_base"}),
    ("opencode", {"kind": "helper", "forked_from": "ses_base"}),
])
def test_original_launch_is_the_fallback_not_latest_resume(backend, provenance):
    s = {"sid": "self", "title": "", "backend": backend, "created": 9_000_000, **provenance}
    steps = fork_steps("not-self")  # own launch message unavailable
    assert [x["i"] for x in T.own_steps(s, steps)] == list(range(4, 9))
    assert T.basic_records(s, steps)[0]["start"]["idx"] == 4


@pytest.mark.parametrize("provenance", [
    {"kind": "seat", "forked_from": "sb-base", "created": 8_999_000},
    {"kind": "helper", "forked_from": "sb-base", "created": 8_999_000},
    {"kind": "fork", "forked_from": "ses_mgr", "created": 8_999_000},
])
def test_opencode_seat_helper_and_quick_forks_use_typed_provenance(provenance):
    steps = fork_steps("ses_self")
    steps[4]["text"] = "Reworded launch message."
    assert T.basic_records({"sid": "ses_self", "title": "", **provenance}, steps)[0]["start"]["idx"] == 4


def test_unknown_provenance_keeps_legacy_numbers_and_an_empty_fork_has_no_base_work():
    s = {"sid": "cc-self", "title": "", "created": 9_000_000}
    steps = fork_steps("cc-other")[:4]
    assert T.own_steps(s, steps) is steps
    assert T.basic_records(s, steps)[0]["start"]["tokens"] == 38_010
    # Prompt wording or a bare kind never drops earlier steps; an explicit fork boundary with only base steps leaves none.
    s["kind"] = "fork"
    assert T.own_steps(s, steps) is steps
    empty = {**s, "forked_from": "cc-other"}
    assert T.own_steps(empty, steps) == []
    assert T.basic_records(empty, steps) == []
    assert T.analyze_session(empty, steps)["segments"] == []


def test_forked_implementer_phases_and_growth_ignore_base_calls_and_preserve_peek_indexes():
    s = {"sid": "cc-self", "title": "Retitled implementer", "backend": "claude", "agent": "opus", "socket": "[ap:SELF]",
         "kind": "fork", "forked_from": "cc-ancestor", "created": 8_999_000, "row": "IMPL.primary"}
    steps = fork_steps(s["sid"])[:7]
    base = T.compact_call("Edit", {"file_path": REPO + "/base.py"})
    steps[1]["calls"] = [base]
    read = T.compact_call("Read", {"file_path": REPO + "/fork.py"})
    T.finish_call(read, "Read file fork.py\n1: code", True)
    steps[5]["calls"] = [read]
    edit = T.compact_call("Edit", {"file_path": REPO + "/fork.py"})
    steps[6]["calls"] = [edit]
    (r,) = T.classify_all([(s, steps)], {s["sid"]}, now_ms=LATER)["segments"]
    assert r["kind"] == "fresh" and r["start"]["idx"] == 4
    assert bd(r, "first_source_read") == (5, 336_499) and bd(r, "first_edit") == (6, 621_558)
    assert r["calls"]["src-edit"] == 1 and r["startup_tokens"] == 336_499
    assert sum(p["ms"] for p in r["phases"].values() if p) == 660_000
    assert sum(r["growth_by_activity"].values()) == 621_558 - 336_499


@pytest.mark.parametrize("cmd,kind", [
    ("cd /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt && awk 'NR>=4990 && NR<=5070' nexus_map_codebase.py", "src-read?"),
    ("sed -n '1,80p' /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/tests/test_x.py", "src-read?"),
    ("git diff --stat && wc -l /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/src/a.py", "other"),   # not a read
    ("python3 gen.py > /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/src/out.py", "src-edit?"),
    ("cat > /mnt/c/tmp/x/run.py <<'EOF'\nopen('a','w')\nEOF", "scratch"),
    ("cd /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt && .venv/bin/python scripts/run_tests.py --tier fast", "test"),
    ("bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh quick --agent x", "delegate"),
    ("cat /mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/README.md", "other"),
])
def test_shell_kind(cmd, kind):
    assert T.shell_kind(cmd, "")[0] == kind


REPO = T.REPOS + "wnmt"


@pytest.mark.parametrize("tool,inp,out,kind", [
    ("glob", {"path": REPO, "pattern": "*.py"}, REPO + "/a.py", "probe"),
    ("glob", {"path": REPO, "pattern": "*AGENT*"}, "No files found", "probe"),
    ("list", {"path": REPO}, "a.py\nb.py", "probe"),
    ("read", {"path": REPO}, "Read directory " + REPO + "\na.py", "probe"),
    ("read", {"path": REPO + "/src"}, "<type>directory</type>\n<entries>a.py</entries>", "probe"),
    ("read", {"path": REPO + "/a.py"}, "Read file a.py, lines 1-2\n1: x = 1", "src-read"),
    ("read", {"path": REPO + "/Makefile"}, "Read file Makefile, lines 1-2\n1: all:", "src-read"),
    ("read", {"path": REPO + "/README.md"}, "Read file README.md, lines 1-2\n1: docs", "doc-read"),
    ("grep", {"path": REPO}, "No matches found", "probe"),
    ("grep", {"path": REPO}, "Found 1 matches\na.py:1: x = 1", "src-read"),
    ("Grep", {"path": REPO}, "Found 1 file\n" + REPO + "/a.py", "probe"),
    ("Grep", {"path": REPO, "output_mode": "count"}, "a.py:20", "probe"),
    ("Grep", {"path": REPO, "output_mode": "content"}, "a.py:1: x = 1", "src-read"),
    ("shell", {"workdir": REPO, "command": "rg thing src/a.py"}, "", "probe"),
])
def test_source_requires_contents_not_names_or_empty_results(tool, inp, out, kind):
    c = T.compact_call(tool, inp)
    T.finish_call(c, out, True)
    assert T.base_category(c)[0] == kind


def test_failed_file_read_is_not_source():
    c = T.compact_call("read", {"path": REPO + "/missing.py"})
    T.finish_call(c, "No such file", False)
    assert T.base_category(c)[0] == "probe"


@pytest.mark.parametrize("cmd,kind", [
    ("ls src/a.py", "probe"),
    ("find src -name '*.py'", "other"),
    ("git ls-files '*.py'", "other"),
    ("rg --files src", "other"),
    ("rg -l thing src/a.py", "other"),
    ("grep -ncl thing src/a.py", "other"),
    ("git show --name-only HEAD:src/a.py", "other"),
    ("git diff --numstat src/a.py", "other"),
    ("ls src/a.py; cat README.md", "probe"),
    ("cmp <(git diff -- src/a.py) /mnt/c/tmp/a.patch", "other"),
    ("git diff -- src/a.py | cmp - /mnt/c/tmp/a.patch", "other"),
    ("cat src/a.py | wc -l", "other"),
    ("cat src/a.py | sha256sum", "other"),
    ("cat src/a.py | timeout 5s wc -l", "other"),
    ("timeout 5s cmp <(git diff -- src/a.py) /mnt/c/tmp/a.patch", "other"),
    ("cmp <(git diff -- src/a.py) /mnt/c/tmp/a.patch; git diff -- src/a.py", "src-read?"),
    ("git show 'HEAD:src/a.py'", "src-read?"),
    ("git -C '" + REPO + "' show HEAD:src/a.py", "src-read?"),
    ("git show HEAD:docs/guide.md", "other"),
    ("cat 'src/space name.py'", "src-read?"),
    ("head -n 30 'src/a.py'", "src-read?"),
    ("python3 -c \"from pathlib import Path; print(Path('src/a.py').read_text())\"", "src-read?"),
    ("python -c \"print(open('src/a.py').read())\"", "src-read?"),
    ("python3 - <<'PY'\nfrom pathlib import Path\np=Path('src/a.py')\nlines=p.read_text().splitlines()\n"
     "print('\\n'.join(lines[10:20]))\nPY", "src-read?"),
    ("python3 - <<'PY'\nwith open('src/a.py') as f:\n print(f.readlines()[1:10])\nPY", "src-read?"),
    ("python3 -c \"from pathlib import Path; print(len(Path('src/a.py').read_text()))\"", "other"),
    ("python3 -c \"from pathlib import Path; print(Path('src/a.py').read_text() == 'x')\"", "other"),
    ("python3 -c \"from pathlib import Path; print(Path('src/a.py').name)\"", "other"),
    ("python3 -c \"from pathlib import Path; print(Path('README.md').read_text())\"", "other"),
    ("python3 -c \"from pathlib import Path; print(Path('/mnt/c/tmp/a.py').read_text())\"", "other"),
    ("python3 -c \"from pathlib import Path; print(Path('src/a.py').read_text())\" | wc -l", "other"),
    ("python3 - <<'PY' | wc -l\nfrom pathlib import Path\nprint(Path('src/a.py').read_text())\nPY", "other"),
    ("python3 - <<'PY'\nfrom pathlib import Path\nif False:\n print(Path('src/a.py').read_text())\nPY", "other"),
    ("python3 - <<'PY'\nfrom pathlib import Path\nif True:\n print(Path('src/a.py').read_text())\nPY", "src-read?"),
    ("python3 - <<'PY'\nfrom pathlib import Path\nif condition():\n print(Path('src/a.py').read_text())\nPY", "src-read-unknown"),
    ("python3 - <<'PY'\nfrom pathlib import Path\nimport json\ndest=Path('/mnt/c/tmp/evidence')\n"
     "names=['one','two']\na=json.loads((dest/(names[0]+'.json')).read_text())\nprint(a['tree_hash'])\nPY", "other"),
    ("python3 -c \"from pathlib import Path; print(Path(dynamic_path()).read_text())\"", "src-read-unknown"),
    ("python3 -c \"from pathlib import Path; print(Path(custom_path('docs', 'a.py')).read_text())\"", "src-read-unknown"),
    ("python3 -c \"from pathlib import Path; print(custom_transform(Path('src/a.py').read_text()))\"", "src-read-unknown"),
])
def test_shell_contents_vs_listings_and_python_windows(cmd, kind):
    assert T.shell_kind(cmd, REPO)[0] == kind


@pytest.mark.parametrize("consumer", ["print", "query"])
def test_python_output_does_not_expand_unrelated_literal_products(monkeypatch, consumer):
    """A loop's SQL or diagnostic strings are not candidate filenames."""
    script = (
        "from pathlib import Path\n"
        "Path('report.json').read_text()\n"
        "for name in ['alpha', 'beta', 'gamma']:\n"
        f" {consumer}(name + name + name + name + name + name)\n"
        "print('done')\n"
    )
    tree = ast.parse(script)
    additions = []

    class Literal(str):
        def __add__(self, other):
            additions.append((self, other))
            return Literal(super().__add__(other))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            node.value = Literal(node.value)
    monkeypatch.setattr(T.ast, "parse", lambda _script: tree)
    assert T.python_source_read(script, lambda path: path) == ("", "")
    assert additions == []


@pytest.mark.parametrize("expression", [
    "Path('src/' + 'a.py').read_text()",
    "'\\n'.join(Path('src/' + name + '.py').read_text() for name in ['a', 'b'])",
    "custom_transform(Path('src/' + 'a.py').read_text())",
])
def test_python_output_still_resolves_paths_and_propagates_source(expression):
    script = "from pathlib import Path\nprint(" + expression + ")\n"
    expected = "src-read-unknown" if expression.startswith("custom_transform") else "src-read?"
    assert T.python_source_read(script, lambda path: REPO + "/" + path)[0] == expected


def test_opaque_earlier_python_is_flagged_without_moving_b1():
    def call(tool, inp):
        c = T.compact_call(tool, inp)
        T.finish_call(c, "some output", True)
        return c
    steps = [
        {"i": 0, "k": "user", "t": 1000, "text": "job"},
        {"i": 1, "k": "assistant", "t": 2000, "occ": 20_000, "calls": [call("shell", {
            "command": "python3 -c \"print(open(dynamic_path()).read())\"", "workdir": REPO})]},
        {"i": 2, "k": "assistant", "t": 3000, "occ": 30_000, "calls": [call("read", {"path": REPO + "/a.py"})]},
    ]
    seg = T.analyze_segment(steps, 0, 3, T.new_ctx("[ap:SOCKET]"), "ses_x")
    assert seg["boundaries"]["first_source_read"]["idx"] == 2
    assert [(k, code) for k, code, _ in seg["flags"]] == [(T.REVIEW, "b1_uncertain")]


@pytest.mark.parametrize("cmd,out,kind", [
    ("timeout 30s git grep -n -E 'some_fn' HEAD -- .", "HEAD:src/a.py:20: def some_fn():", "src-read?"),
    ("timeout 30s git grep -n -E 'some_fn' HEAD -- .", "HEAD:docs/guide.md:20: some_fn", "other"),
    ("timeout 30s git grep -n -E 'some_fn' HEAD -- .", "", "probe"),
    ("timeout 30s git grep -l some_fn HEAD -- .", "HEAD:src/a.py", "other"),
    ("env -u TOKEN timeout 30s git show 'HEAD:src/a.py'", "source text", "src-read?"),
    ("git diff", "diff --git a/src/a.py b/src/a.py\n+code", "src-read?"),
    ("git diff --stat", "src/a.py | 10 +++++", "other"),
    ("sed -n '1,30p' scripts/run_tests.py", "source text", "src-read?"),
    ("env -u TOKEN .venv/bin/python scripts/run_tests.py > /mnt/c/tmp/test.log; tail -7 /mnt/c/tmp/test.log",
     "src/a.py:123: AssertionError\n4 failed", "test"),
    ("python3 -m pytest; cat /mnt/c/tmp/pytest.log", "src/a.py:123: AssertionError", "test"),
])
def test_shell_output_paths_and_runner_diagnostics(cmd, out, kind):
    c = T.compact_call("shell", {"command": cmd, "workdir": REPO})
    T.finish_call(c, out, True)
    assert T.base_category(c)[0] == kind


@pytest.mark.parametrize("path,kind", [
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/src/a.py", "repo-src"),
    ("E:\\__daniel347x\\__Dan_Root\\__repos\\wnmt\\docs\\guide.md", "repo-doc"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/tmp/proto/load.py", "scratch"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/result.json", "scratch"),
    ("E:\\__daniel347x\\__Dan_Root\\__repos\\oc-scratch\\opencode-companion\\fixtures\\load.py", "scratch"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/legacy/proof.md", "scratch"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md", "scratch"),
    ("/mnt/c/tmp/evidence/x.json", "scratch"),
    ("/home/someone/notes.py", "other"),
])
def test_path_kind(path, kind):
    assert T.path_kind(path) == kind


@pytest.mark.parametrize("marker", ["gitfile", "gitdir"])
def test_checkout_marker_under_tmp_does_not_make_its_neighbors_source(tmp_path, marker):
    root = tmp_path / "program-061" / "branch"
    root.mkdir(parents=True)
    if marker == "gitfile":
        (root / ".git").write_text("gitdir: /repo/.git/worktrees/branch\n", encoding="utf-8")
    else:
        (root / ".git").mkdir()
    assert T.path_kind(str(root / "new" / "source.py")) == "repo-src"
    assert T.path_kind(str(root / "docs" / "make.py")) == "repo-doc"
    for path in ("tmp/scratch.py", "tmp_script.py", "tests/.runs/result.json", "tests/.last_run.json",
                 ".pytest_cache/data.json", "src/__pycache__/data.py", "../branch-scratch/probe.py"):
        assert T.path_kind(str(root / path)) == "scratch"


@pytest.mark.parametrize("root", [
    "/home/fixture-user/oc-worktrees/removed-branch",
    "/mnt/c/tmp/phase-fixture/removed-branch/wt",
    T.REPOS + "oc-worktrees/removed-branch",
])
def test_conventional_worktree_paths_outlive_checkout(root):
    assert T.path_kind(root + "/src/edit.py") == "repo-src"
    assert T.path_kind(root + "/docs/guide.md") == "repo-doc"
    assert T.path_kind(root + "/tmp/probe.py") == "scratch"


def job_call(tool, inputs, output="done", ok=True):
    call = T.compact_call(tool, inputs)
    T.finish_call(call, output, ok)
    return call


def job_steps(*calls):
    return [{"i": 0, "k": "user", "t": 1, "text": "job"}] + [
        {"i": i, "id": str(i), "k": "assistant", "t": 1 + i, "occ": i * 1000, "calls": [call]}
        for i, call in enumerate(calls, 1)
    ]


def test_removed_worktree_reads_and_document_patch_place_boundaries():
    root = "/mnt/c/tmp/phase-fixture/removed checkout"
    steps = job_steps(
        job_call("shell", {"cwd": REPO, "command": f"git worktree add --lock --reason 'proof branch' "
                 f"-b branch '{root}' origin/main"}, "Preparing worktree\nHEAD is now at abc123"),
        job_call("Read", {"file_path": "/mnt/c/tmp/phase-fixture/scratch/check.py"}, "x = 1"),
        job_call("Read", {"file_path": "docs/guide.md", "cwd": root}, "guide"),
        job_call("shell", {"command": f"cd '{root}/src' && sed -n '1,4p' main.py"}, "x = 1"),
        job_call("Edit", {"file_path": root + "/src/main.py"}, "not applied", ok=False),
        job_call("patch", {"workdir": root, "patchText": "*** Update File: docs/guide.md\n@@\n-old\n+new"}),
        job_call("read", {"path": r"C:\tmp\phase-fixture\removed checkout\src\main.py"}, "Read file main.py\nx = 1"),
        job_call("workflowy_node", {"verb": "append_note", "params": {"node_handle": "[ap:SOCKET]"}}),
    )
    (segment,) = T.analyze_session({"sid": "ses_fixture", "socket": "[ap:SOCKET]"}, steps)["segments"]
    assert [p["cat"] for p in segment["placed"]][1:] == [
        "scratch", "doc-read", "src-read?", "other", "src-edit", "src-read", "report",
    ]
    assert bd(segment, "first_source_read") == (4, 4000)
    assert bd(segment, "first_edit") == (6, 6000)
    assert bd(segment, "first_report_write") == (8, 8000)


def test_own_socket_and_git_working_directory_supply_roots_without_leaking_to_other_sessions():
    root = T.REPOS + "oc-scratch/opencode-companion/phase-fixture"
    named, git, unrelated = (root + suffix for suffix in ("/named worktree", "/git worktree", "/other"))
    steps = job_steps(
        job_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:SOCKET]"}},
                 f"[name: not editable] [ap:SOCKET] Test\n\n- **Worktree:** `{named}`"),
        job_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:HELPER]"}},
                 f"[name: not editable] [ap:HELPER] Test\n\nworking_directory: {unrelated}"),
        job_call("bash", {"command": "cd 'git worktree' && git status --short", "workdir": root}, ""),
        job_call("read", {"path": unrelated + "/scratch.py"}, "Read file scratch.py\na = 1"),
        job_call("read", {"path": "src/a.py", "workdir": git}, "Read file a.py\na = 1"),
        job_call("edit", {"path": "src/a.py"}),
        job_call("edit", {"path": git + "-neighbor/src/a.py"}),
    )
    session = {"sid": "ses_fixture", "socket": "[ap:SOCKET]", "cwd": named}
    (segment,) = T.analyze_session(session, steps)["segments"]
    assert [p["cat"] for p in segment["placed"]][3:] == ["scratch", "src-read", "src-edit", "scratch"]
    (other,) = T.analyze_session({"sid": "ses_other", "cwd": named}, steps[-2:])["segments"]
    assert other["boundaries"]["first_edit"] is None


def test_shell_worktree_read_and_write_still_exclude_scratch_targets():
    root = "/mnt/c/tmp/phase-fixture/wt"
    assert T.shell_kind("git -C wt show HEAD:src/a.py", root.rsplit("/", 1)[0])[0] == "src-read?"
    assert T.shell_kind("sed -i 's/old/new/' src/a.py", root)[0] == "src-edit?"
    assert T.shell_kind("printf '%s' new > 'docs/guide.md'", root)[0] == "src-edit?"
    assert T.shell_kind("printf '%s' new > '../scratch/guide.md'", root)[0] != "src-edit?"
    assert T.shell_kind("sed -i -e 's/old/new/' tmp/mock.py", root)[0] != "src-edit?"
    assert T.shell_kind("""python3 -c "Path('tmp/mock.py').write_text('x')" """, root)[0] != "src-edit?"


def test_unsuccessful_or_quoted_git_add_does_not_make_scratch_a_checkout():
    root = "/mnt/c/tmp/phase-fixture/not-a-checkout"
    command = f"git -C {REPO} worktree add {root} HEAD"
    steps = job_steps(job_call("bash", {"command": command}, "fatal: not a valid object name", ok=False),
                      job_call("bash", {"command": f"echo '{command}'"}, command),
                      job_call("write", {"path": root + "/probe.py"}))
    (segment,) = T.analyze_session({"sid": "ses_fixture"}, steps)["segments"]
    assert segment["boundaries"]["first_edit"] is None


def test_open_code_shell_exit_and_pending_edit_do_not_set_worktree_boundary():
    root = "/mnt/c/tmp/phase-fixture/not-a-checkout"
    step = T.oc_step(1, "msg_shell", "assistant", 2, {"content": [
        {"type": "tool", "name": "shell", "state": {"status": "completed", "metadata": {"exit": 128},
         "input": {"command": f"git -C {REPO} worktree add {root} HEAD"}}},
        {"type": "tool", "name": "edit", "state": {"status": "running", "input": {
            "path": root + "/wt/src/file.py"}}},
    ]})
    assert step["calls"][0]["shell_exit"] == 128
    steps = [step, *job_steps(job_call("write", {"path": root + "/probe.py"}))[-1:]]
    (segment,) = T.analyze_session({"sid": "ses_fixture"}, steps)["segments"]
    assert [p["cat"] for p in segment["placed"]] == ["other", "other", "scratch"]
    assert segment["boundaries"]["first_edit"] is None


@pytest.mark.parametrize("session,ctx,expected", [
    ({"role": "implementer", "title": "Retitled"}, {}, ("IMPLEMENTER", "room")),
    ({"role": "prompt_author", "title": "Retitled"}, {}, ("PROMPT AUTHOR", "room")),
    ({"role": "helper", "title": "Retitled"}, {}, ("HELPER", "room")),
    ({"role": "worker", "title": "Retitled"}, {}, ("WORKER", "room")),
    ({"row": "IMPL.primary", "title": "Retitled"}, {}, ("IMPLEMENTER", "room row")),
    ({"row": "IMPL.step_up", "title": "Retitled"}, {}, ("IMPLEMENTER", "room row")),
    ({"row": "PROMPT_AUTHOR", "title": "Retitled"}, {}, ("PROMPT AUTHOR", "room row")),
    ({"row": "CONSOLIDATOR.report", "title": "Retitled"}, {}, (None, "")),
    ({"row": "AUDIT_SPEC.strictness", "title": "Retitled"}, {}, (None, "")),
    ({"title": "[ap:Z362II]-018 ▸ ⚖️ RESULT · [ap:DZA9UW] · IMPLEMENTER · Leg 6 · continues"}, {}, (None, "")),
    ({"title": "Retitled"}, {"srole": "STEP_DOWN_IMPLEMENTER"}, (None, "")),
])
def test_session_role_uses_typed_metadata_never_title(session, ctx, expected):
    assert T.session_role(session, ctx) == expected


def test_role_label_unit_and_formatting():
    assert T.SUPPORTED_TELEMETRY_ROLES == frozenset({"IMPLEMENTER"})
    assert T._row_code_to_role("IMPL.primary") == "IMPLEMENTER"
    assert T._row_code_to_role("PROMPT_AUTHOR") == "PROMPT AUTHOR"
    assert T._row_code_to_role("HELPER.Implementer") == "HELPER"
    assert T._row_code_to_role("UNKNOWN.row") is None
    assert T.normalize_role("step_down_implementer") == "STEP DOWN IMPLEMENTER"
    assert T.normalize_role("not recorded") is None
    assert not hasattr(T, "role_of_label") and not hasattr(T, "unit_of") and not hasattr(T, "leg_of")
    assert not hasattr(T, "role_of_title") and not hasattr(T, "oc_stamp")
    assert T.job_label(6) == "Leg 6" and T.job_label(None) == "fresh"
    assert T.socket_of([{"k": "user", "text": "Your socket is [ap:ABCDEF]."}], None) == ""
    assert T.socket_of([], "[ap:ABCDEF]") == "[ap:ABCDEF]"
    assert (T.kt(50_264), T.kt(431_175), T.kt(None), T.kt(6_928, sign=True)) == ("50.3 KT", "431 KT", "—", "+6.9 KT")
    assert T.short_sid("ses_eac38000affeSFv3D0cwcrXZ0Y") == "ses_eac38000a"
    assert T.short_sid("cc-26927f06-595a-43ba-96aa-c1e0b7145e63") == "cc-26927f06"
    assert T.model_label("quick-sol61-fast-xhigh") == "Sol Fast" and T.model_label("quick-opus55-xhigh") == "Opus"
    assert T.norm_handle("d07bdd3b-546b-4999-816f-9d8262c3c602") == "d07bdd3b" and T.norm_handle("[ap:X1]") == "[ap:X1]"


def test_socket_facts_only_from_a_read_of_the_note_head():
    head = "[name: not editable] [ap:C7XMUC] ⚖️ RESULT · Leg 2 · continues\n\nLeg 2 of job [ap:2805XL]. " \
           "Read … session_role: IMPLEMENTER\n"
    c = T.compact_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:C7XMUC]"}})
    T.finish_call(c, head, True)
    assert (c["job"], c["srole"], c["head"][:8]) == ("[ap:2805XL]", "IMPLEMENTER", "[name: n")
    windowed = T.compact_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:VH80XA]", "offset": 200}})
    T.finish_call(windowed, "204 | Leg 3 of job [ap:VH80XA]\n205 | session_role: IMPLEMENTER", True)
    assert not {"job", "srole", "head"} & set(windowed)


# ------------------------------------------------------------------------------------------------ loaders and cache


def claude_records():
    """A small native transcript: interleaved blocks of one response, parallel tools, a task notification, a steer,
    meta and sidechain records (skipped), a tool error."""
    def asst(mid, blocks, usage, at):
        return {"type": "assistant", "timestamp": at, "message": {"id": mid, "model": "claude-opus-5-5",
                                                                   "content": blocks, "usage": usage}}
    u = {"input_tokens": 2, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 50, "output_tokens": 5}
    return [
        {"type": "user", "timestamp": "2026-10-19T10:00:00Z", "message": {"content": "You are a QUICK WORKER … "
                                                                                      "Your socket is [ap:ABC123]: …"}},
        {"type": "user", "isMeta": True, "timestamp": "2026-10-19T10:00:00Z", "message": {"content": "meta"}},
        asst("m1", [{"type": "tool_use", "id": "t1", "name": "mcp__workflowy__node",
                     "input": {"verb": "read", "params": {"node_handle": "[ap:ABC123]"}}}], u, "2026-10-19T10:00:05Z"),
        {"type": "attachment", "timestamp": "2026-10-19T10:00:05Z", "attachment": {
            "type": "queued_command", "prompt": "Dan's mid-turn words\nsecond line", "source_uuid": "q1"}},
        asst("m1", [{"type": "tool_use", "id": "t2", "name": "Read",
                     "input": {"file_path": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"}}],
             {**u, "output_tokens": 40}, "2026-10-19T10:00:06Z"),
        {"type": "user", "timestamp": "2026-10-19T10:00:07Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "[name: not editable] [ap:ABC123] ⚡ QUICK · "
                                                                    "IMPLEMENTER · U9\n\nsession_role: IMPLEMENTER"}]}},
        {"type": "assistant", "isSidechain": True, "timestamp": "2026-10-19T10:00:07Z",
         "message": {"id": "side", "content": [], "usage": u}},
        {"type": "user", "timestamp": "2026-10-19T10:00:08Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "x = 1\n"}]}]}},
        asst("m2", [{"type": "tool_use", "id": "t3", "name": "Edit",
                     "input": {"file_path": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"}}],
             {**u, "cache_read_input_tokens": 2000}, "2026-10-19T10:01:00Z"),
        {"type": "user", "timestamp": "2026-10-19T10:01:01Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t3", "is_error": True, "content": "no match"}]}},
        {"type": "user", "timestamp": "2026-10-19T10:01:30Z", "origin": {"kind": "task-notification"},
         "message": {"content": "<task-notification>helper done</task-notification>"}},
        {"type": "user", "timestamp": "2026-10-19T10:02:00Z", "message": {"content": "Dan rules: keep going"}},
        {"type": "attachment", "timestamp": "2026-10-19T10:02:01Z", "attachment": {
            "type": "queued_command", "prompt": "Dan rules: queued steer", "source_uuid": "q2"}},
        {"type": "attachment", "timestamp": "2026-10-19T10:02:02Z", "attachment": {
            "type": "queued_command", "prompt": "<task-notification>queued done</task-notification>",
            "commandMode": "task-notification", "origin": {"kind": "task-notification"}}},
        asst("m3", [{"type": "text", "text": "done"}], {**u, "cache_read_input_tokens": 2500}, "2026-10-19T10:03:00Z"),
    ]


def test_load_steps_claude_projects_native_transcript_items_and_usage(tmp_path):
    recs = claude_records()
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    inv = T.Inventory(room=object())
    steps, how = T.load_steps(inv, {"sid": "cc-test", "engine": "claude", "transcript_path": str(path)})
    assert how == "read" and len(steps) == 9
    assert [s["k"] for s in steps] == ["user", "assistant", "user", "assistant", "synthetic", "user", "user",
                                       "synthetic", "assistant"]
    first = steps[1]["calls"]
    assert [c["tool"] for c in first] == ["wf.node", "read"]
    assert first[0]["head"].startswith("[name:") and first[0]["srole"] == "IMPLEMENTER" and first[1]["out_len"] == 6
    assert steps[1]["occ"] == 1052 and steps[3]["occ"] == 2052 and steps[8]["occ"] == 2552
    assert steps[3]["calls"][0]["ok"] is False
    assert steps[2]["text"] == "Dan's mid-turn words\nsecond line"
    assert steps[4]["k"] == "synthetic" and steps[7]["k"] == "synthetic"
    assert [s["i"] for s in steps] == list(range(9))
    assert steps[0]["t"] == T.stamp_ms("2026-10-19T10:00:00Z")


def _opencode_transport(messages):
    def request(path: str):
        if "/message" in path:
            return 200, {"data": list(messages), "cursor": {}}
        return 404, {"message": f"unknown path {path}"}
    return request


def test_load_steps_opencode_reads_streaming_and_completed_tool_lifecycle():
    messages = [
        {"id": "msg_000", "type": "user", "time": {"created": 1000},
         "text": "You are a QUICK WORKER (session ses_x). Your socket is [ap:ABC123]: …"},
        {"id": "msg_001", "type": "assistant", "time": {"created": 2000},
         "tokens": {}, "content": [{"type": "tool", "name": "read", "state": {"status": "running", "input": {
             "filePath": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"}}}]},
        {"id": "msg_002", "type": "assistant", "time": {"created": 3000, "completed": 5000},
         "tokens": {"input": 5, "cache": {"read": 100, "write": 0}},
         "content": [{"type": "tool", "name": "read", "state": {"status": "completed", "input": {
             "filePath": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"},
             "content": [{"type": "text", "text": "abc"}]}}]},
    ]
    inv = T.Inventory(room=object(), request=_opencode_transport(messages))
    steps, how = T.load_steps(inv, {"sid": "ses_x", "engine": "opencode"})
    assert how == "read" and [s["i"] for s in steps] == [0, 1, 2]
    assert steps[1]["occ"] == 0 and steps[1]["calls"][0]["ok"] is False
    assert steps[2]["occ"] == 105 and steps[2]["calls"][0]["out_len"] == 3
    assert steps[2]["calls"][0]["tool"] == "read" and steps[2]["t"] == 3000


# ------------------------------------------------------------------------------------------------ refreezing


def freeze(sids=None) -> None:
    """Freeze selected GOLDEN sessions (all by default), without rewriting other sessions' historical snapshots."""
    inv = T.Inventory()
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for sid in sids or GOLDEN:
        if sid not in GOLDEN:
            raise SystemExit(f"not a GOLDEN session: {sid}")
        s = inv.resolve(sid)
        steps, _ = T.load_steps(inv, s, use_cache=False)
        meta = {k: s.get(k) for k in META_KEYS}
        with gzip.open(FIXTURES / f"{sid}.json.gz", "wt", encoding="utf-8", compresslevel=9) as f:
            json.dump({"session": meta, "steps": steps}, f, ensure_ascii=False, separators=(",", ":"))
        print(f"{sid}: {len(steps)} steps")


if __name__ == "__main__" and "--freeze" in sys.argv:
    freeze(sys.argv[sys.argv.index("--freeze") + 1:])


# Relay series role helpers were retired with the legacy oc_stamp metadata; SUPPORTED_TELEMETRY_ROLES and
# _row_code_to_role are covered in test_role_label_unit_and_formatting.
