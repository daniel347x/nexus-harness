"""W6-Engine-Typed Chain 1 r1 Track 1A: standalone proofs for WO-1, WO-2 and WO-6 on the ``41c14e14`` baseline.

WO-1: ``islands.replace_fenced_island`` keeps a multi-key fence's separators and slices an HTML-entity body on the
original characters. WO-2: the typed SQLite pause is the one authority (``oc_seal_status.pause_hold``,
``Meta._typed_program_authority``), fail-closed on an unreadable or unmigrated store and never back to Workflowy.
WO-6: ``root_id`` is seeded at birth and backfilled by the keeper, and an explicit ``None`` clears a typed pointer on
both the index projection and ``Room.program``.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from engine.meta import islands, rules
from engine.store import Store

T0 = 1_800_000_000.0
PAUSED = T0 + 100
P = "[ap:PROG01]"


def quick_note() -> str:
    """The real quick root note (its second fence carries ``policy:`` and ``quick_state:`` together)."""
    import oc_quick
    return oc_quick.root_note_text(
        root=P, job="[ap:JOB001]", parent="[ap:PARENT]", route="fresh", map_handles=[],
        worker="quick-ds41opencode-flash", fork_from=None, before=None, authority="Dan: 'run it'",
        state="seeded", worker_sid=None, record=None, now="2026-12-11T23:00:00Z", day="2026-12-11")


def shared_body(note: str, key: str) -> str:
    """The one fenced body that carries ``key`` plus a sibling top-level key."""
    for body in re.findall(r"```yaml\n(.*?)```", note, re.DOTALL):
        if re.search(rf"(?m)^{re.escape(key)}[ \t]*:", body) and body.count("\n\n") >= 1:
            return body
    raise AssertionError(f"no shared fence carries {key}")


def typed_store():
    """This test's own engine store (conftest points OC_ENGINE_DIR at the test's tmp), past both gates."""
    from engine import prog
    store = Store.open()
    prog.ProgRecords.ensure(store)
    owner = prog.ProgRecords(store, clock=lambda: PAUSED)
    owner.mark_migrated(at=PAUSED - 1)
    owner.mark_engine_typed_migrated(at=PAUSED)
    return store


# --------------------------------------------------------------------------- WO-1


def test_wo1_policy_replacement_in_the_real_quick_root_note_keeps_quick_state_valid():
    """The real root note's ``policy:`` + ``quick_state:`` fence: replacing only ``policy`` re-parses with both keys
    intact, keeps the blank separator line, and a second identical call is byte-identical."""
    note = quick_note()
    rendered = islands.render_policy({"profile": "quick", "job": "[ap:JOB001]", "route": "fresh",
                                      "worker": "a-different-worker"})
    updated = islands.replace_fenced_island(note, "policy", rendered)
    assert updated != note
    body = shared_body(updated, "quick_state")
    parsed = yaml.safe_load(body)
    assert parsed["policy"]["worker"] == "a-different-worker"
    assert parsed["quick_state"]["state"] == "seeded"
    assert "\n\nquick_state:" in updated                     # the separator newline survived the splice
    assert islands.replace_fenced_island(updated, "policy", rendered) == updated


def test_wo1_a_program_pause_sibling_fence_keeps_its_separator_and_siblings_verbatim():
    """``program_pause:`` sharing a fence with ``program_interface:``: only the pause mapping is replaced, the sibling
    block and the blank line between them stay byte-for-byte, and the result re-parses."""
    note = ("```yaml\nprogram_pause:\n  paused_at: \"2026-12-04T00:00:00Z\"\n  by: Dan\n"
            "\nprogram_interface:\n  schema_version: 1\n```\n")
    updated = islands.replace_fenced_island(note, "program_pause",
                                            islands.render_program_pause({"paused_at": "2026-12-05T00:00:00Z",
                                                                          "by": "Dan", "via": "app:desktop"}))
    assert "\n\nprogram_interface:\n  schema_version: 1\n" in updated
    parsed = yaml.safe_load(updated.split("```yaml\n")[1].split("```")[0])
    assert parsed["program_interface"] == {"schema_version": 1}
    assert parsed["program_pause"] == {"paused_at": "2026-12-05T00:00:00Z", "by": "Dan", "via": "app:desktop"}
    assert islands.replace_fenced_island(updated, "program_pause",
                                         islands.render_program_pause({"paused_at": "2026-12-05T00:00:00Z",
                                                                       "by": "Dan", "via": "app:desktop"})) == updated


def test_wo1_an_html_entity_body_slices_the_original_characters_and_stays_valid_yaml():
    """A fence that only parses after ``html.unescape`` (Workflowy's ``&quot;``/``&amp;``): replacing the later
    ``program_pause:`` leaves the sibling entity line verbatim and the unescaped body parses with both keys."""
    note = ("```yaml\nprogram_interface:\n  schema_version: 1\n  title: &quot;Hello &amp; World&quot;\n"
            "\nprogram_pause:\n  paused_at: \"2026-12-04T00:00:00Z\"\n  by: Dan\n```\n")
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(note.split("```yaml\n")[1].split("```")[0])      # raw entities do not parse
    updated = islands.replace_fenced_island(note, "program_pause",
                                            islands.render_program_pause({"paused_at": "2026-12-05T00:00:00Z",
                                                                          "by": "Dan"}))
    body = updated.split("```yaml\n")[1].split("```")[0]
    assert 'title: &quot;Hello &amp; World&quot;\n' in body            # verbatim: never re-encoded by us
    parsed = yaml.safe_load(html.unescape(body))
    assert parsed["program_interface"]["title"] == "Hello & World"
    assert parsed["program_pause"]["paused_at"] == "2026-12-05T00:00:00Z"


# --------------------------------------------------------------------------- WO-2


def test_wo2_pause_hold_confirms_a_typed_pause_with_no_workflowy_block(monkeypatch):
    """FM-3 mirror absent: the root note holds no ``program_pause`` block at all, SQLite holds the pause, and
    ``pause_hold`` escalates to Program Core fresh and answers a confirmed hold."""
    import oc_seal_status as status
    from engine.prog import ProgRecords
    note = quick_note()
    assert "program_pause" not in note
    store = typed_store()
    try:
        ProgRecords(store, clock=lambda: PAUSED).set_pause(
            P, by="Dan", via="app:desktop", paused_at=PAUSED, why="coming back to it after the trial")
        asked = []

        async def core(core_id, *, fresh):
            asked.append((core_id, fresh))
            body = ProgRecords.pause(store, P).body
            return SimpleNamespace(pause=rules.pause_now(body, now=PAUSED + 60))
        monkeypatch.setattr(status, "program_core", core)
        held = asyncio.run(status.pause_hold("PROG01", note))
    finally:
        store.close()
    assert asked == [("PROG01", True)], held
    assert held["confirmed"] is True and held["since"] == PAUSED and held["by"] == "Dan", held
    assert held["why"].startswith("paused since ")


def test_wo2_pause_hold_answers_none_without_asking_program_core_when_sqlite_has_no_row(monkeypatch):
    """A readable, migrated store with no pause row is a clean "no pause": Program Core is never asked, whatever the
    note says (here it even carries a pause block, which the typed authority ignores)."""
    import oc_seal_status as status
    store = typed_store()
    store.close()

    async def refuse(*_a, **_k):
        raise AssertionError("Program Core must not be asked when SQLite holds no pause row")
    monkeypatch.setattr(status, "program_core", refuse)
    assert asyncio.run(status.pause_hold("PROG01", quick_note() + "```yaml\nprogram_pause:\n  by: Dan\n```\n")) is None


def test_wo2_pause_hold_fails_closed_on_an_unmigrated_store(monkeypatch):
    """An engine store past ``mark_migrated`` but before the engine_typed cutover is UNKNOWN, never "unpaused"."""
    import oc_seal_status as status
    from engine import prog
    store = Store.open()
    try:
        prog.ProgRecords.ensure(store)
        prog.ProgRecords(store, clock=lambda: PAUSED).mark_migrated(at=PAUSED - 1)
    finally:
        store.close()

    async def refuse(*_a, **_k):
        raise AssertionError("Program Core must not be asked while the typed store is unmigrated")
    monkeypatch.setattr(status, "program_core", refuse)
    held = asyncio.run(status.pause_hold("PROG01", quick_note()))
    assert held is not None and held["confirmed"] is False and held["since"] is None
    assert held["why"].startswith("paused as far as can be told: ")
    assert "engine_typed cutover pending" in held["why"]


def test_wo2_pause_hold_fails_closed_when_the_engine_store_is_unreadable(monkeypatch):
    """A corrupt ``engine.sqlite3`` is UNKNOWN (fail closed), never a silent ``None``."""
    import oc_seal_status as status
    import os
    path = Path(os.environ["OC_ENGINE_DIR"]) / "engine.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this file is not a sqlite database")
    held = asyncio.run(status.pause_hold("PROG01", quick_note() + "```yaml\nprogram_pause:\n  by: Dan\n```\n"))
    assert held is not None and held["confirmed"] is False
    assert held["why"].startswith("paused as far as can be told: engine store unreadable (")


def test_wo2_typed_program_authority_is_cleanly_unmigrated_then_fail_closed_never_workflowy():
    """A bare store is cleanly unmigrated ``(False, None, None)``; after the gate with no pause row the answer is a
    clean absence that NEVER falls back to the Workflowy record; a store that cannot be read answers a ``{'problem'}``
    body that ``rules.pause_now`` turns into ``{'unknown'}``."""
    from engine.meta import Meta
    bare = Store.memory()
    meta = Meta(bare, None)
    assert meta._typed_program_authority(P) == (False, None, None)
    assert meta._typed_authority_batch([P]) == {P: (False, None, None)}
    bare.close()

    store = typed_store()
    store.close()
    # the same Meta over a live, migrated store with no typed row: a clean absence, and the Workflowy record is ignored
    live = typed_store()
    try:
        meta = Meta(live, None)
        migrated, body, config = meta._typed_program_authority(P)
        assert (migrated, body, config) == (True, None, None)
        workflowy = rules.pause_record("```yaml\nprogram_pause:\n  paused_at: \"2026-12-05T03:00:00Z\"\n"
                                       "  by: Dan\n  via: app:desktop\n```\n")
        assert workflowy is not None
        assert rules.pause_now(body if migrated else workflowy) is None
    finally:
        live.close()
    # ... and a store that cannot be read at all: fail closed, never (False, None, None) and never {}
    broken = typed_store()
    meta = Meta(broken, None)
    broken.close()
    migrated, body, config = meta._typed_program_authority(P)
    assert migrated is True and config is None
    assert body["problem"].startswith("could not be read from the typed engine store (")
    assert rules.pause_now(body) == {"unknown": body["problem"]}
    batch = meta._typed_authority_batch([P, "[ap:OTHER1]"])
    assert set(batch) == {P, "[ap:OTHER1]"}
    assert all(row[0] is True and row[1] == body and row[2] is None for row in batch.values())


# --------------------------------------------------------------------------- WO-6


def test_wo6_both_birth_seeds_persist_root_id_and_sensitivity_resolves_by_uuid_and_prefix():
    """``oc_quick``'s and ``oc_launch``'s birth seeds write ``meta_program_truth.root_id``, so
    ``Room.program_sensitivity`` answers exactly (never ``unknown_coverage``) by full UUID and by its 8-hex prefix."""
    import oc_launch
    import oc_quick
    from engine.meta import records as durable
    from engine.prog import ProgRecords
    from engine.room import Room
    store = typed_store()
    store.close()
    uuid_a, uuid_b = "aaaaaaa1-0000-4000-8000-000000000001", "bbbbbbb2-0000-4000-8000-000000000002"
    oc_quick.seed_program_birth("[ap:QK0001]", kind="quick", root_id=uuid_a,
                                sensitivity_class="company_restricted")
    oc_launch.seed_program_birth("[ap:LN0001]", kind="full", root_id=uuid_b)
    store = Store.open()
    try:
        truth_a = durable.program_truth(store, "[ap:QK0001]")
        truth_b = durable.program_truth(store, "[ap:LN0001]")
        assert truth_a["root_id"] == uuid_a and truth_a["sensitivity_class"] == "company_restricted"
        assert truth_b["root_id"] == uuid_b and truth_b["sensitivity_class"] == "standard"
        room = Room.over(store)
        for token, facing in ((uuid_a, True), (uuid_a[:8], True), (uuid_b, False), (uuid_b[:8], False)):
            answer = room.program_sensitivity(token)
            assert answer.get("error") in (None, {}), answer
            assert answer["data"]["company_facing"] is facing, (token, answer)
    finally:
        store.close()


def test_wo6_meta_step_backfills_root_id_and_keeps_the_company_restricted_class():
    """A truth row born without ``root_id`` gains it on the keeper's next pass, while ``company_restricted`` and every
    other durable field stay exactly as they were."""
    from engine.meta import records as durable
    from engine.prog import ProgRecords
    from test_engine_meta import C1, QUICK_NOTE, build, card
    meta, feeds, _clock = build(note=QUICK_NOTE)
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))   # the tracked session names P
    durable.ensure(meta.store)
    ProgRecords.ensure(meta.store)
    owner = ProgRecords(meta.store, clock=lambda: PAUSED)
    owner.mark_migrated(at=PAUSED - 1)
    owner.mark_engine_typed_migrated(at=PAUSED)
    meta.set_program_meta(P, sensitivity_class="company_restricted", kind="quick", job_ap="[ap:JOB001]")
    born = durable.program_truth(meta.store, P)
    assert born["root_id"] is None and born["sensitivity_class"] == "company_restricted"
    assert meta.step(T0 + 200)["errors"] == []
    grown = durable.program_truth(meta.store, P)
    from engine.meta import index
    assert grown["root_id"] == "root-uuid", (grown, index.program(meta.store, P))
    assert grown["sensitivity_class"] == "company_restricted"
    assert grown["job_ap"] == born["job_ap"] == "[ap:JOB001]"
    assert grown["kind"] == "quick"


def test_wo6_set_program_meta_none_clears_every_typed_pointer_on_index_and_room():
    """An explicit ``None`` clears a typed pointer on BOTH the ``meta_programs`` projection and ``Room.program``'s
    answer, across all eight typed columns; a value written again comes back."""
    from engine.meta import index
    from engine.room import Room
    from test_engine_meta import meta_over
    store = Store.memory()
    meta = meta_over(store=store)
    pointers = {"job_ap": "[ap:JOB001]", "card_node_uuid": "card-uuid-1", "working_notes_uuid": "notes-uuid-1",
                "skyview_ap": "[ap:SKY001]", "brief_ap": "[ap:BRF001]", "project_map_ap": "[ap:MAP001]",
                "source_commit": "abc1234"}
    meta.set_program_meta(P, kind="quick", sensitivity_class="standard", **pointers)
    row = index.program(store, P)
    assert {column: row[column] for column in pointers} == pointers
    room = Room.over(store, meta=meta)
    assert {column: room.program(P)["data"][column] for column in pointers} == pointers
    meta.set_program_meta(P, **{column: None for column in pointers})
    row = index.program(store, P)
    assert {column: row[column] for column in pointers} == {column: None for column in pointers}
    data = room.program(P)["data"]
    assert {column: data[column] for column in pointers} == {column: None for column in pointers}
    assert data["sensitivity_class"] == "standard" and data["kind"] == "quick"
    meta.set_program_meta(P, skyview_ap="[ap:SKY002]")
    assert index.program(store, P)["skyview_ap"] == "[ap:SKY002]"
    assert room.program(P)["data"]["skyview_ap"] == "[ap:SKY002]"
    store.close()
