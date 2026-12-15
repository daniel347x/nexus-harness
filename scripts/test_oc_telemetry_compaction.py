"""The Programs pane's role-free context line shows a run's pre-compaction peak and its compactions (Unit 4, M1).

A Neon Conductor that peaked near Antigravity's ~512K compaction wall read `context 36.5 → 121 KT`, as though it had
handed over at 121K ([ap:9ZGNN8] Q2, Q5). oc_telemetry counts each conversation's CHECKPOINT steps on the invocation
that holds them (clock.checkpoints), basic_records derives each job segment's peak and compaction count from steps it
already had, and pane_texts shows the peak between the first and last context, ⚡ marking the compactions.
An ordinary run keeps its line byte for byte. Display only; the steps come straight from the engine decoders.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

import oc_telemetry as T

MIN = 60_000
T0 = 1_700_000_000_000                  # ms; a non-zero start, so a run has a wall clock
NEON = {"sid": "agy-6c50ccaa-ed05-4d9c-a81c-c4bb22493693", "engine": "antigravity",
        "backend": "antigravity", "title": "[ap:PROGAA]-067 ▸ Conductor"}
PLAIN = {"sid": "cc-x", "engine": "claude", "backend": "claude", "title": ""}


def step(i, at, occ=None, checkpoints=None, kind="assistant", text=""):
    st = {"i": i, "id": f"m{i}", "k": kind, "t": at}
    if kind == "assistant":
        st["calls"] = []
        if occ is not None:
            st["occ"] = occ
        if checkpoints is not None:      # what a decoder leaves on an Antigravity invocation
            st["clock"] = {"checkpoints": checkpoints}
    else:
        st["text"] = text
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
    message = step(7, T0 + 30 * MIN, kind="user", text="FOLLOW-UP from your conductor: another job")
    return neon_conductor_steps() + [message, *later]


def with_boundary(base, steps):
    """Room messages carry the segment boundary: a delivered 'carry' message whose native_id matches the user step."""
    messages = [{"native_id": st["id"], "kind": "carry"} for st in steps
                if st["k"] == "user" and st.get("text", "").startswith("FOLLOW-UP")]
    return {**base, "messages": messages} if messages else base


def test_each_follow_up_job_carries_only_its_own_compactions():
    quiet = [step(8, T0 + 30 * MIN, 130_000, 1), step(9, T0 + 39 * MIN, 180_000, 1)]
    steps = follow_up_steps(*quiet)
    first, second = T.basic_records(with_boundary(NEON, steps), steps)
    assert (first["compactions"], second["compactions"]) == (1, 0)
    assert T.pane_texts(first)[0] == COMPACTED
    assert T.pane_texts(second) == ("context 130 → 180 KT · 9 min",) * 2           # the earlier ⚡ is not carried over
    # A second job that compacted again after its own responses: its own peak and count.
    grew = [step(8, T0 + 30 * MIN, 400_000, 1), step(9, T0 + 35 * MIN, 509_000, 1), step(10, T0 + 36 * MIN, None, 2),
            step(11, T0 + 39 * MIN, 150_000, 2)]
    steps = follow_up_steps(*grew)
    rec, = T.basic_records(with_boundary(NEON, steps), steps)[1:]
    assert (rec["compactions"], rec["peak"]["tokens"]) == (1, 509_000)
    assert T.pane_texts(rec) == ("context 400 → peak 509 ⚡ → 150 KT · 9 min",) * 2
    # Compacted before any response of that job was recorded: the ⚡ alone, and a later peak is not called the peak.
    at_once = [step(8, T0 + 30 * MIN, 60_000, 2), step(9, T0 + 39 * MIN, 90_000, 2)]
    steps = follow_up_steps(*at_once)
    rec, = T.basic_records(with_boundary(NEON, steps), steps)[1:]
    assert rec["compactions"] == 1 and rec["peak"] is None
    assert T.pane_texts(rec) == ("context 60.0 → ⚡ → 90.0 KT · 9 min",) * 2


def test_a_record_without_the_new_fields_still_reads_as_before():
    plain = {"key": "k#0", "segment": 0, "kind": "fresh", "label": "fresh",
             "start": {"idx": 0, "t": T0, "tokens": 336_499}, "end": {"idx": 3, "t": T0 + 11 * MIN, "tokens": 621_558}}
    assert T.pane_texts(plain) == ("context 336 → 622 KT · 11 min",) * 2
    seg, = T.pane_entry(PLAIN, "IMPLEMENTER", "title", [plain], False)["segments"]
    assert (seg["peakTokens"], seg["compactions"]) == (None, 0)
    assert T.pane_texts({"start": {"t": 1, "tokens": None}, "end": {"t": 2, "tokens": None}}) == (None, None)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _agy_transcript(path):
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\nlaunch\n</USER_REQUEST>", "created_at": _iso(T0)},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 36_500, "cache_read_tokens": 0, "output_tokens": 10, "created_at": _iso(T0 + MIN)},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 200_000, "cache_read_tokens": 0, "output_tokens": 10, "created_at": _iso(T0 + 4 * MIN)},
        {"step_index": 3, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 508_505, "cache_read_tokens": 0, "output_tokens": 10, "created_at": _iso(T0 + 10 * MIN)},
        {"step_index": 4, "type": "CHECKPOINT", "source": "SYSTEM", "status": "DONE", "content": "",
         "created_at": _iso(T0 + 11 * MIN)},
        {"step_index": 5, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 77_949, "cache_read_tokens": 0, "output_tokens": 10, "created_at": _iso(T0 + 12 * MIN)},
        {"step_index": 6, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 121_000, "cache_read_tokens": 0, "output_tokens": 10, "created_at": _iso(T0 + 18 * MIN)},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_an_agy_transcript_checkpoint_carries_the_count_to_the_pane_line(tmp_path):
    path = _agy_transcript(tmp_path / "transcript_full.jsonl")
    inv = T.Inventory(room=object())
    s = {**NEON, "transcript_path": str(path),
         "engine_session_id": "7ab29230-d1b4-43d0-b016-2fd0cc434618"}
    steps, reason = T.load_steps(inv, s)
    assert reason == "read"
    assistant = [st for st in steps if st["k"] == "assistant"]
    assert [st.get("occ") for st in assistant] == [36_500, 200_000, 508_505, 77_949, 121_000]
    assert [st["clock"]["checkpoints"] for st in assistant] == [0, 0, 0, 1, 1]
    rec, = T.basic_records(s, steps)
    assert (rec["compactions"], rec["peak"]["tokens"]) == (1, 508_505)
    assert T.pane_texts(rec) == (COMPACTED,) * 2
