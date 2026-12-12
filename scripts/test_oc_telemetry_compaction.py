"""The Programs pane's role-free context line shows a run's pre-compaction peak and its compactions (Unit 4, M1).

A Neon Conductor that peaked near Antigravity's ~512K compaction wall read `context 36.5 → 121 KT`, as though it had
handed over at 121K ([ap:9ZGNN8] Q2, Q5). oc_telemetry now counts each native conversation's CHECKPOINT steps on the
invocation that holds them (clock.checkpoints), basic_records derives each job segment's peak and compaction count from
steps it already had, and pane_texts shows the peak between the first and last context, ⚡ marking the compactions.
An ordinary run keeps its line byte for byte. Display only: nothing here reads a new source.
"""

import json
import sqlite3

import pytest

import oc_telemetry as T
import test_oc_telemetry_agy as A

MIN = 60_000
T0 = 1_700_000_000_000                  # ms; a non-zero start, so a run has a wall clock
NEON = {"sid": "agy-" + A.HOST, "backend": "antigravity", "title": "[ap:PROGAA]-067 ▸ Conductor"}
PLAIN = {"sid": "cc-x", "backend": "claude", "title": ""}


def step(i, at, occ=None, checkpoints=None, kind="assistant"):
    st = {"i": i, "k": kind, "t": at}
    if kind == "assistant":
        st["calls"] = []
        if occ is not None:
            st["occ"] = occ
        if checkpoints is not None:      # what _enrich_agy_steps leaves on a Neon invocation
            st["clock"] = {"checkpoints": checkpoints}
    return st


def neon_conductor_steps():
    """36.5K → 509K, the native CHECKPOINT (its own invocation pairs no occupancy), 77K → 121K, in 18 minutes."""
    return [step(0, T0, kind="user"),
            step(1, T0 + MIN, 36_500, 0),
            step(2, T0 + 4 * MIN, 200_000, 0),
            step(3, T0 + 10 * MIN, 508_505, 0),
            step(4, T0 + 11 * MIN, None, 1),
            step(5, T0 + 12 * MIN, 77_949, 1),
            step(6, T0 + 18 * MIN, 121_000, 1)]


COMPACTED = "context 36.5 → peak 509 ⚡ → 121 KT · 18 min"


def test_a_compacted_neon_run_shows_its_peak_and_the_compaction():
    rec, = T.basic_records(NEON, neon_conductor_steps())
    assert rec["compactions"] == 1
    assert rec["peak"] == {"idx": 3, "t": T0 + 10 * MIN, "tokens": 508_505}
    assert (rec["start"]["tokens"], rec["end"]["tokens"]) == (36_500, 121_000)      # first and last, as before
    assert T.pane_texts(rec) == (COMPACTED,) * 2
    entry = T.pane_entry(NEON, "CONDUCTOR", "listed", [rec], False, neon_conductor_steps())
    seg, = entry["segments"]
    assert (seg["peakTokens"], seg["compactions"], seg["startTokens"], seg["endTokens"]) == (508_505, 1, 36_500, 121_000)
    assert seg["short"] == seg["full"] == seg["shortLive"] == seg["shortDone"] == COMPACTED
    assert seg["line"].endswith(COMPACTED)            # the detail's line still names the run before it


def test_a_peak_far_above_the_last_context_shows_without_the_mark_when_no_compaction_was_recorded():
    steps = neon_conductor_steps()
    for st in steps:                                    # a backend that records no compaction counter
        st.pop("clock", None)
    rec, = T.basic_records(PLAIN, steps)
    assert rec["compactions"] == 0 and rec["peak"]["tokens"] == 508_505
    assert T.pane_texts(rec) == ("context 36.5 → peak 509 → 121 KT · 18 min",) * 2


@pytest.mark.parametrize("start,peak,end,line", [
    (336_499, 621_558, 621_558, "context 336 → 622 KT · 11 min"),
    (36_500, 121_000, 121_000, "context 36.5 → 121 KT · 11 min"),
    (100_000, 115_000, 100_000, "context 100 → 100 KT · 11 min"),      # exactly 1.15 of the last figure: still ordinary
    (100_000, 508_505, 508_505, "context 100 → 509 KT · 11 min"),      # the peak is the first figure: already shown
])
def test_an_ordinary_run_keeps_its_line_byte_for_byte(start, peak, end, line):
    steps = [step(0, T0, kind="user"), step(1, T0, start), step(2, T0 + 5 * MIN, peak), step(3, T0 + 11 * MIN, end)]
    rec, = T.basic_records(PLAIN, steps)
    assert rec["compactions"] == 0 and rec["peak"]["tokens"] == peak
    assert T.pane_texts(rec) == (line,) * 2
    assert "peak" not in line and "⚡" not in line
    just_over = [step(0, T0, kind="user"), step(1, T0, 100_000), step(2, T0 + 5 * MIN, 115_001), step(3, T0 + 11 * MIN, 100_000)]
    assert T.pane_texts(T.basic_records(PLAIN, just_over)[0]) == ("context 100 → peak 115 → 100 KT · 11 min",) * 2


def follow_up_steps(*later):
    message = step(7, T0 + 30 * MIN, kind="user")
    message["text"] = "FOLLOW-UP from your conductor: another job"
    return neon_conductor_steps() + [message, *later]


def test_each_follow_up_job_carries_only_its_own_compactions():
    quiet = [step(8, T0 + 30 * MIN, 130_000, 1), step(9, T0 + 39 * MIN, 180_000, 1)]
    first, second = T.basic_records(NEON, follow_up_steps(*quiet))
    assert (first["compactions"], second["compactions"]) == (1, 0)
    assert T.pane_texts(first)[0] == COMPACTED
    assert T.pane_texts(second) == ("context 130 → 180 KT · 9 min",) * 2           # the earlier ⚡ is not carried over
    # A second job that compacted again after its own responses: its own peak and count.
    grew = [step(8, T0 + 30 * MIN, 400_000, 1), step(9, T0 + 35 * MIN, 509_000, 1), step(10, T0 + 36 * MIN, None, 2),
            step(11, T0 + 39 * MIN, 150_000, 2)]
    rec, = T.basic_records(NEON, follow_up_steps(*grew))[1:]
    assert (rec["compactions"], rec["peak"]["tokens"]) == (1, 509_000)
    assert T.pane_texts(rec) == ("context 400 → peak 509 ⚡ → 150 KT · 9 min",) * 2
    # Compacted before any response of that job was recorded: the ⚡ alone, and a later peak is not called the peak.
    at_once = [step(8, T0 + 30 * MIN, 60_000, 2), step(9, T0 + 39 * MIN, 90_000, 2)]
    rec, = T.basic_records(NEON, follow_up_steps(*at_once))[1:]
    assert rec["compactions"] == 1 and rec["peak"] is None
    assert T.pane_texts(rec) == ("context 60.0 → ⚡ → 90.0 KT · 9 min",) * 2


def test_a_record_without_the_new_fields_still_reads_as_before():
    plain = {"key": "k#0", "segment": 0, "kind": "fresh", "label": "fresh",
             "start": {"idx": 0, "t": T0, "tokens": 336_499}, "end": {"idx": 3, "t": T0 + 11 * MIN, "tokens": 621_558}}
    assert T.pane_texts(plain) == ("context 336 → 622 KT · 11 min",) * 2
    seg, = T.pane_entry(PLAIN, "IMPLEMENTER", "title", [plain], False)["segments"]
    assert (seg["peakTokens"], seg["compactions"]) == (None, 0)
    assert T.pane_texts({"start": {"t": 1, "tokens": None}, "end": {"t": 2, "tokens": None}}) == (None, None)


# ---------------------------------------------------------------------------------------------------- the Neon enrichment

NAT = ("nat-u4-compaction", 1)      # (native conversation, generation): one conversation's rows and steps


def tool_call(at):
    return {"name": "read_file", "args": {"Path": "/repo/a.py", "toolSummary": "what the agent says it does"}, "id": f"u4c{at}"}


def planner(at, occ, conv):
    read = min(50_000, occ)
    return {"seq": at, "generation": conv[1], "native_session_id": conv[0], "step_index": at, "native_type": "PLANNER_RESPONSE",
            "native_source": "MODEL", "native_status": "DONE", "text": "", "calls": [],
            "usage": {"input_tokens": occ - read, "cache_read_tokens": read, "output_tokens": 100}}


def generic(at, conv):
    return {"seq": 100 + at, "generation": conv[1], "native_session_id": conv[0], "step_index": at, "native_type": "GENERIC",
            "native_source": "MODEL", "native_status": "DONE", "text": "",
            "calls": [{"nativeCallId": f"u4c{at}", "outputBytes": 1, "outputSource": "committed-step"}]}


def checkpoint(at, conv):
    return {"seq": 200 + at, "generation": conv[1], "native_session_id": conv[0], "step_index": at, "native_type": "CHECKPOINT",
            "native_source": "SYSTEM", "native_status": "DONE", "text": "", "calls": []}


def hook_step(i, gen, conv, init, calls=()):
    meta = {"generation": gen, "native_session_id": conv, "initial_num_steps": init, "calls": [
        {"call": {"tool": "read", "out_len": 0}, "step_idx": at, "call_id": f"u4c{at}", "native_session_id": conv} for at in calls]}
    return {"i": i, "k": "assistant", "t": T0 + i * MIN, "calls": [], "clock": {}, "_agy_hook": meta}


def test_enrichment_counts_each_conversations_checkpoints_on_the_invocation_that_holds_them():
    # Generation 1's conversation: a CHECKPOINT at native step 6, inside the fourth invocation's window [6, 8).
    # Generation 2 (a resume) is another conversation with its own step numbers and its own CHECKPOINT, at step 1.
    steps = [hook_step(0, 1, "c1", 0, (1,)), hook_step(1, 1, "c1", 2, (3,)), hook_step(2, 1, "c1", 4, (5,)),
             hook_step(3, 1, "c1", 6, (7,)), hook_step(4, 1, "c1", 8, (9,)), hook_step(5, 1, "c1", 10),
             hook_step(6, 2, "c2", 0, (1,)), hook_step(7, 2, "c2", 2, (3,))]
    one, two = ("c1", 1), ("c2", 2)
    rows = [planner(0, 1_000, one), generic(1, one), planner(2, 3_000, one), generic(3, one), planner(4, 508_505, one),
            generic(5, one), checkpoint(6, one), generic(7, one), planner(8, 77_949, one), generic(9, one),
            planner(10, 121_000, one), generic(1, two), checkpoint(1, two), planner(2, 90_000, two), generic(3, two)]
    T._enrich_agy_steps(steps, rows, usage_offered=True)
    assert [st.get("occ") for st in steps] == [1_000, 3_000, 508_505, None, 77_949, 121_000, None, 90_000]
    # The count rises on the invocation the CHECKPOINT fired in, and the resumed generation's continues it.
    assert [st["clock"]["checkpoints"] for st in steps] == [0, 0, 0, 1, 1, 1, 2, 2]
    # A conversation with no CHECKPOINT counts zero on every invocation.
    bare = [hook_step(0, 1, "c3", 0, (1,)), hook_step(1, 1, "c3", 2)]
    T._enrich_agy_steps(bare, [planner(0, 1_000, ("c3", 1)), generic(1, ("c3", 1)), planner(2, 3_000, ("c3", 1))],
                        usage_offered=True)
    assert [st["clock"]["checkpoints"] for st in bare] == [0, 0] and bare[1]["occ"] == 3_000


def compacted_host(tmp_path):
    """A host database holding one Neon Conductor whose hooks.bin and stored events show the compacted run above."""
    path = tmp_path / "host.sqlite3"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE agy_records(kind TEXT NOT NULL, host_uuid TEXT NOT NULL, record_key TEXT NOT NULL,
          body TEXT NOT NULL, PRIMARY KEY(kind,host_uuid,record_key));
        CREATE TABLE agy_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);
        CREATE TABLE agy_backfill(host_uuid TEXT PRIMARY KEY, order_epoch INTEGER NOT NULL);
        CREATE TABLE agy_versions(host_uuid TEXT PRIMARY KEY, version INTEGER NOT NULL);
    """)
    root = tmp_path / "antigravity"
    con.execute("INSERT INTO agy_records VALUES ('execution', ?, '', ?)",
                (A.HOST, json.dumps({**A.execution(A.HOST), "run_dir": str(root / A.HOST / "generation-1")})))
    con.execute("INSERT INTO agy_backfill VALUES (?, 1)", (A.HOST,))
    con.execute("INSERT INTO agy_versions VALUES (?, 10)", (A.HOST,))
    hooks = [(0.0, "SessionStart", {"conversationId": NAT[0], "lastUserInput": A.LAUNCH})]
    # Six invocations (seconds after the host clock's T0, the steps they start at, their one tool call's step):
    # the fourth is the CHECKPOINT's own (nothing pairs to it), the fifth is the first after it.
    plan = [(60, 1, 2), (240, 3, 4), (600, 5, 6), (660, 7, None), (720, 8, 9), (1080, 10, 11)]
    for n, (at, init, call_at) in enumerate(plan):
        hooks.append((float(at), "PreInvocation", {"conversationId": NAT[0], "invocationNum": n, "initialNumSteps": init,
                                                   **({"lastUserInput": A.LAUNCH} if n == 0 else {})}))
        if call_at is not None:
            hooks.append((float(at) + 1, "PreToolUse", {"conversationId": NAT[0], "stepIdx": call_at, "toolCall": tool_call(call_at)}))
            hooks.append((float(at) + 2, "PostToolUse", {"conversationId": NAT[0], "stepIdx": call_at,
                                                         "toolCall": tool_call(call_at), "result": "x", "error": ""}))
        hooks.append((float(at + 3), "PostInvocation", {"conversationId": NAT[0], "invocationNum": n}))
    for n, (at, event, payload) in enumerate(hooks):
        A.append_hook(con, root, A.HOST, 1, at, event, payload, f"u4cb{n:02d}")
    con.commit()
    con.close()
    events = [planner(1, 36_500, NAT), planner(3, 200_000, NAT), planner(5, 508_505, NAT), planner(8, 77_949, NAT),
              planner(10, 121_000, NAT), checkpoint(7, NAT), *[generic(at, NAT) for at in (2, 4, 6, 9, 11)]]
    return {**NEON, "host_db": str(path), "socket": "[ap:SOCKAA]", "cwd": "/repo"}, events


def test_a_hooks_and_events_read_carries_the_count_to_the_pane_line(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s, events = compacted_host(tmp_path)
    steps, reason = T.agy_steps(s, use_cache=False, events_reader=lambda _sid: {"rows": events}, usage_state="usage")
    assert reason is None
    assert [st.get("occ") for st in steps if st["k"] == "assistant"] == [36_500, 200_000, 508_505, None, 77_949, 121_000]
    assert [st["clock"]["checkpoints"] for st in steps if st["k"] == "assistant"] == [0, 0, 0, 1, 1, 1]
    rec, = T.basic_records(s, steps)
    assert (rec["compactions"], rec["peak"]["tokens"]) == (1, 508_505)
    assert T.pane_texts(rec) == (COMPACTED,) * 2


def test_steps_cached_before_the_count_existed_are_read_again(tmp_path, monkeypatch):
    assert T.AGY_STEPS_VERSION == 6
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    s, events = compacted_host(tmp_path)
    stale = {"host_ident": [T.AGY_STEPS_VERSION - 1, "written before the count existed"], "steps": [], "reason": None}
    monkeypatch.setattr(T, "cache_get", lambda _key: dict(stale))
    written = []
    monkeypatch.setattr(T, "cache_put", lambda _key, state: written.append(state))
    steps, _ = T.agy_steps(s, use_cache=True, events_reader=lambda _sid: {"rows": events}, usage_state="usage")
    assert [st["clock"]["checkpoints"] for st in steps if st["k"] == "assistant"] == [0, 0, 0, 1, 1, 1]
    assert len(written) == 1 and written[0]["host_ident"][0] == T.AGY_STEPS_VERSION
