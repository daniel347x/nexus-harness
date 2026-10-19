"""oc_telemetry: the loaders, the rules and the golden sessions of the feasibility study [ap:9J9VCU], offline.

The golden sessions are frozen under fixtures/telemetry/ in the tool's own compact form (one gzipped JSON per session:
its metadata and compact steps), so these tests never read the live databases. Refreeze them from the live records
(WSL, after a deliberate extraction change) with:  python3 scripts/test_oc_telemetry.py --freeze
"""
import gzip
import json
import sqlite3
import sys
from pathlib import Path

import pytest

import oc_claude_view
import oc_telemetry as T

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
}
META_KEYS = ("sid", "backend", "title", "agent", "model", "program", "socket", "kind", "host_role", "created", "updated")
LATER = 4_000_000_000_000   # 'now' far after every fixture: nothing is live


def load_fixture(sid):
    with gzip.open(FIXTURES / f"{sid}.json.gz", "rt", encoding="utf-8") as f:
        d = json.load(f)
    return d["session"], d["steps"]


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
    assert bd(s1, "first_report_write") == (57, 264_441)
    assert s1["startup_tokens"] == 157_171 and s1["flags"] == []
    assert s1["line"].startswith("N07 · ses_eae1fc423 · Sol Fast · fresh · start-up 157 KT · edit@186 KT")
    # the follow-up carries context: never start-up; its provisional Ledger capture mid-implementation is flagged and
    # finalization is placed after the last file edit
    assert s2["kind"] == "follow_up" and s2["startup_tokens"] is None and s2["carried_tokens"] == 274_216
    assert "carried 274 KT" in s2["line"]
    assert [f["code"] for f in s2["flags"]] == ["report_before_last_edit"]
    assert bd(s2, "first_report_write") == (218, 405_353)
    assert bd(s3, "first_edit") == (242, 442_512)


def test_n07_leg6_shell_read_is_flagged_and_unit_comes_from_the_job():
    res = classify("ses_eae1fc423ffeFmtv1Wa6KXIkeL", "ses_eac38000affeSFv3D0cwcrXZ0Y")
    (leg6,) = segs(res, "ses_eac38000affeSFv3D0cwcrXZ0Y")
    assert bd(leg6, "first_source_read") == (4, 50_264)
    assert bd(leg6, "first_edit") == (5, 57_192)
    assert leg6["boundaries"]["first_source_read"]["via"] == "shell (parsed)"
    assert {f["code"] for f in leg6["flags"]} == {"b1_shell", "report_before_last_edit"}
    # the report-evidence etch under the job root [ap:65U1XB] (named by the leg's socket) starts finalization
    assert bd(leg6, "first_report_write") == (146, 427_020)
    assert leg6["job_root"] == "[ap:65U1XB]" and leg6["unit"] == "N07" and leg6["label"] == "Leg 6"
    assert leg6["role_source"] == "title"
    assert leg6["line"] == ("N07 · ses_eac38000a · Sol Fast · Leg 6 · start-up 50.3 KT · edit@57.2 KT · "
                            "report@427 KT · end 481 KT · 0/0/96/14 min · ⚑2")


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
    assert bd(rs[0], "first_source_read") == (17, 158_593)
    for r in rs:
        assert r["boundaries"]["first_edit"] is None
        assert r["phases"]["implementation"] is None
        assert r["boundaries"]["first_report_write"] is not None
        assert "no_edit" in [n["code"] for n in r["notes"]]
        assert "(no edit)" in r["line"]
    assert bd(rs[0], "first_report_write")[0] == 35


def test_doctrine_implementer_reports_by_target_not_keywords():
    sid = "ses_ead29a579ffeikSwkuC55ESien"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_edit") == (7, 42_302)     # a new Toolkit page: real Workflowy work, not a report
    assert r["boundaries"]["first_edit"]["category"] == "wf-work"
    assert bd(r, "first_report_write")[0] == 72
    # editing pages ABOUT Results and PARTIALs is work: a keyword rule found 24 false report writes here
    assert r["calls"].get("report", 0) <= 6 and r["calls"]["wf-work"] > 20
    assert r["role"] == "IMPLEMENTER" and r["unit"] is None


def test_earlier_legs_children_are_own_report_targets():
    family = ("ses_ead9c070cffe5Pr1YDOY67Pzeo", "ses_ead773012ffeNX2r0iEVA3ijok", "ses_ead584896ffevHHQvMO7oWlBnT")
    res = classify(*family)
    (leg3,) = segs(res, family[2])
    # SymbolRegister · U01 [ap:GGBJOI] was created by leg 1 under the socket: leg 3's register edit is report writing
    assert bd(leg3, "first_report_write")[0] == 147
    assert leg3["boundaries"]["first_report_write"]["what"] == "node.edit [ap:GGBJOI] (own)"
    # alone, the same write is still recognised by its target: the edit's own result names the node a register
    (alone,) = segs(classify(family[2]), family[2])
    assert alone["boundaries"]["first_report_write"]["what"] == "node.edit [ap:GGBJOI] (register)"


def test_ued2on_working_note_and_mid_implementation_report():
    sid = "ses_eb2048a54ffeCRflVs18nep52l"
    (r,) = segs(classify(sid), sid)
    assert bd(r, "first_source_read") == (6, 51_316)
    assert bd(r, "first_edit") == (11, 91_716)        # the socket's working test table at #10 is not the first edit
    assert bd(r, "first_report_write") == (40, 141_152)
    assert [f["code"] for f in r["flags"]] == ["report_before_last_edit"]


def test_record_keys_are_stable():
    sid = "ses_eae1fc423ffeFmtv1Wa6KXIkeL"
    r = segs(classify(sid), sid)[0]
    assert set(r) == {"key", "sid", "sid_short", "backend", "program", "unit", "role", "role_source", "agent", "model",
                      "model_label", "title", "socket", "job_root", "segment", "kind", "label", "live", "start", "end",
                      "carried_tokens", "startup_tokens", "boundaries", "phases", "prep_gap", "growth_by_activity",
                      "calls", "helpers", "largest", "flags", "notes", "line"}
    assert set(r["boundaries"]) == {"first_source_read", "first_edit", "first_report_write", "prep_start"}
    assert set(r["phases"]) == {"loading", "recon", "implementation", "finalization"}
    assert set(r["boundaries"]["first_edit"]) == {"idx", "t", "tokens", "category", "what", "via"}
    roll = T.rollup([r])
    assert roll["startup_tokens_fresh"]["median"] == 157_171 and roll["segments"] == 1


# ------------------------------------------------------------------------------------------------ the rules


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


@pytest.mark.parametrize("path,kind", [
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/wnmt/src/a.py", "repo-src"),
    ("E:\\__daniel347x\\__Dan_Root\\__repos\\wnmt\\docs\\guide.md", "repo-doc"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/tmp/proto/load.py", "scratch"),
    ("/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md", "scratch"),
    ("/mnt/c/tmp/evidence/x.json", "scratch"),
    ("/home/someone/notes.py", "other"),
])
def test_path_kind(path, kind):
    assert T.path_kind(path) == kind


@pytest.mark.parametrize("title,role", [
    ("[ap:Z362II]-018 ▸ ⚡ quick worker · [ap:DZA9UW] · IMPLEMENTER · Leg 6 · DISPATCHED", "IMPLEMENTER"),
    ("▸ ⚡ quick worker · Astra implementer: install report-bloat spec", "IMPLEMENTER"),
    ("[ap:Z362II]-014 ▸ seat · [ap:L8IZWU] · PROMPT RECON · strictness pass + implementer · N07's", "PROMPT RECON"),
    ("[ap:S5XKWO]-001 ▸ seat · [ap:VH80XA] · spec author + implementer · then each unit's · resident recon", "PROMPT RECON"),
    ("[ap:9RS4ME]-001 ▸ ⚡ quick helper · [ap:F4YZ39] · helper · fixtures", "HELPER"),
    ("[ap:Z362II]-015 ▸ ⚡ quick worker · [ap:U7QL4R] · STRICTNESS · strictness pass · UnitSpec N07", "STRICTNESS PASS"),
    ("[ap:9RS4ME]-002 ▸ ⚡ quick worker · [ap:KQ5XVT] · QUICK · Findings · MasterSpec · QUICK · FINDINGS AUDITOR",
     "FINDINGS AUDITOR"),
    ("[ap:9RS4ME]-004 ▸ ⚡ quick worker · [ap:C7XMUC] · QUICK · Leg 2 · DISPATCHED", None),
])
def test_role_of_title(title, role):
    assert T.role_of_title(title) == role


def test_role_label_unit_and_formatting():
    assert T.role_of_label("IMPLEMENTER") == "IMPLEMENTER"
    assert T.role_of_label("implementer and then") == "IMPLEMENTER"
    assert T.role_of_label("strictness pass") == "STRICTNESS PASS"
    assert T.role_of_label("whatever") is None
    assert T.unit_of("[ap:Z362II]-009 ▸ ⚡ quick worker · [ap:1YP3KR] · IMPLEMENTER · PARTIAL · stage 0 · N06b") == "N06b"
    assert T.unit_of("… · IMPLEMENTER · stage 0 · CUT-2A") == "CUT-2A"
    assert T.unit_of("[ap:DZA9UW] ↪ Leg 6 · DISPATCHED · quick-sol61-fast-xhigh") is None
    assert (T.kt(50_264), T.kt(431_175), T.kt(None), T.kt(6_928, sign=True)) == ("50.3 KT", "431 KT", "—", "+6.9 KT")
    assert T.short_sid("ses_eac38000affeSFv3D0cwcrXZ0Y") == "ses_eac38000a"
    assert T.short_sid("cc-26927f06-595a-43ba-96aa-c1e0b7145e63") == "cc-26927f06"
    assert T.model_label("quick-sol61-fast-xhigh") == "Sol Fast" and T.model_label("quick-opus55-xhigh") == "Opus"
    assert T.norm_handle("d07bdd3b-546b-4999-816f-9d8262c3c602") == "d07bdd3b" and T.norm_handle("[ap:X1]") == "[ap:X1]"


def test_socket_facts_only_from_a_read_of_the_note_head():
    head = "[name: not editable] [ap:C7XMUC] ↪ Leg 2 · DISPATCHED\n\n**Continuation of U03 on [ap:2805XL].** " \
           "Read … session_role: IMPLEMENTER\n"
    c = T.compact_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:C7XMUC]"}})
    T.finish_call(c, head, True)
    assert (c["job"], c["srole"], c["head"][:8]) == ("[ap:2805XL]", "IMPLEMENTER", "[name: n")
    windowed = T.compact_call("workflowy_node", {"verb": "read", "params": {"node_handle": "[ap:VH80XA]", "offset": 200}})
    T.finish_call(windowed, '204 | resumes: "[ap:VH80XA]"\n205 | session_role: IMPLEMENTER', True)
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
        asst("m3", [{"type": "text", "text": "done"}], {**u, "cache_read_input_tokens": 2500}, "2026-10-19T10:03:00Z"),
    ]


def test_claude_parser_matches_oc_claude_view_indexes_and_usage():
    recs = claude_records()
    p = T.ClaudeParser()
    for r in recs:
        p.feed(r)
    view = oc_claude_view.transcript_messages(recs)
    assert [s["k"] for s in p.steps] == [m["type"] for m in view]
    for s, m in zip(p.steps, view):
        if s["k"] == "assistant":
            tk = m["tokens"]
            assert s["occ"] == tk["input"] + tk["cache"]["read"] + tk["cache"]["write"]
            assert [c["tool"] for c in s["calls"]] == [T.norm_tool(x["name"]) for x in m["content"] if x["type"] == "tool"]
    first = p.steps[1]["calls"]
    assert first[0]["head"].startswith("[name:") and first[0]["srole"] == "IMPLEMENTER" and first[1]["out_len"] == 6
    assert p.steps[2]["calls"][0]["ok"] is False


def test_load_claude_is_incremental_and_waits_for_a_complete_line(tmp_path):
    recs = claude_records()
    lines = [json.dumps(r) + "\n" for r in recs]
    path = tmp_path / "t.jsonl"
    path.write_text("".join(lines[:5]) + lines[5][:20], encoding="utf-8")   # the last line mid-write
    st1, how1 = T.load_claude(path, None)
    assert how1 == "read" and st1["offset"] == len("".join(lines[:5]).encode())
    cached = json.loads(json.dumps(st1))                                     # the cache's JSON round trip
    path.write_text("".join(lines), encoding="utf-8")
    st2, how2 = T.load_claude(path, cached)
    assert how2.startswith("+")
    whole, _ = T.load_claude(path, None)
    assert st2["steps"] == whole["steps"]
    st3, how3 = T.load_claude(path, st2)
    assert how3 == "cached"


def oc_db(tmp_path, rows):
    con = sqlite3.connect(tmp_path / "oc.db")
    con.execute("create table session_message (id text, session_id text, type text, seq integer, time_created integer, "
                "time_updated integer, data text)")
    con.executemany("insert into session_message values (?,?,?,?,?,?,?)", rows)
    con.commit()
    return con


def oc_row(n, mtype, data, updated=None):
    return (f"msg_{n:03d}", "ses_x", mtype, n * 3, 1000 + n, updated or 1000 + n, json.dumps(data))


def test_load_opencode_reads_only_new_or_rewritten_rows(tmp_path):
    user = {"text": "You are a QUICK WORKER (session ses_x). Your socket is [ap:ABC123]: …"}
    streaming = {"content": [{"type": "tool", "name": "read", "state": {"status": "running", "input": {
        "filePath": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"}}}], "tokens": {}}
    done = {"content": [{"type": "tool", "name": "read", "state": {"status": "completed", "input": {
        "filePath": "/mnt/e/__daniel347x/__Dan_Root/__repos/p/src/a.py"}, "content": [{"type": "text", "text": "abc"}]}}],
        "tokens": {"input": 5, "cache": {"read": 100, "write": 0}}}
    con = oc_db(tmp_path, [oc_row(0, "user", user), oc_row(1, "assistant", streaming)])
    st1, how1 = T.load_opencode(con, "ses_x", None)
    assert how1 == "read" and st1["steps"][1]["occ"] == 0
    con.execute("update session_message set data=?, time_updated=? where id='msg_001'", (json.dumps(done), 5000))
    con.execute("insert into session_message values (?,?,?,?,?,?,?)", oc_row(2, "idle", {}, 5001))
    st2, how2 = T.load_opencode(con, "ses_x", json.loads(json.dumps(st1)))
    assert how2 == "+2 rows" and st2["steps"][1]["occ"] == 105 and st2["steps"][1]["calls"][0]["out_len"] == 3
    assert [s["i"] for s in st2["steps"]] == [0, 1, 2]
    assert T.load_opencode(con, "ses_x", st2)[1] == "cached"
    con.execute("delete from session_message where id='msg_000'")              # a revert: rebuilt from scratch
    st3, how3 = T.load_opencode(con, "ses_x", st2)
    assert how3 == "read" and len(st3["steps"]) == 2


def test_cache_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "telemetry")
    T.cache_put("ses_abc", {"backend": "opencode", "steps": [{"i": 0}]})
    assert T.cache_get("ses_abc")["steps"] == [{"i": 0}]
    monkeypatch.setattr(T, "EXTRACT_VERSION", T.EXTRACT_VERSION + 1)
    assert T.cache_get("ses_abc") is None          # an older extraction format is never reused


# ------------------------------------------------------------------------------------------------ refreezing


def freeze() -> None:
    """Rewrite fixtures/telemetry/ from the live records (read-only), one compact session per GOLDEN entry."""
    inv = T.Inventory()
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for sid in GOLDEN:
        s = inv.resolve(sid)
        steps, _ = T.load_steps(inv, s, use_cache=False)
        meta = {k: s.get(k) for k in META_KEYS}
        with gzip.open(FIXTURES / f"{sid}.json.gz", "wt", encoding="utf-8", compresslevel=9) as f:
            json.dump({"session": meta, "steps": steps}, f, ensure_ascii=False, separators=(",", ":"))
        print(f"{sid}: {len(steps)} steps")


if __name__ == "__main__" and "--freeze" in sys.argv:
    freeze()
