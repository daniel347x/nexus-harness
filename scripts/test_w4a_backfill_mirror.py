"""Immutable W4-A acceptance, P2: migration and the one-way root mirror.

The contract names these four public operations but does not fix their Python
argument order or result serialization. ``contract_call`` supplies named input
ports without replacing an operation or implementing its behavior. Assertions
inspect the real SQLite rows and the external Workflowy record after each call.
This file deliberately never imports Keeper; its integration proof belongs to P8.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
import inspect
import json
from types import SimpleNamespace

import pytest
import yaml

from engine.meta import index, rules
from engine.seats import tenures
from test_w4a_seats_tenures_schema import (
    ADMIN, AUTH, BRIEFS, C, N, NOW, O, P, REPORT, SCOPE,
    all_rows, legacy_row, production_module, raw_interface, required, root_note, run, world,
)


ARCH1, ARCH2 = "[ap:W4AR01]", "[ap:W4AR02]"
MGR_DOCK = "[ap:MGR381]"


def plain(value):
    if isinstance(value, dict):
        return value
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return vars(value) if hasattr(value, "__dict__") else value


def count(value):
    return value if isinstance(value, int) else len(value or ())


def contract_call(function, w, **inputs):
    """Bind only declared input names; no return value or production module is faked.

    Names below are aliases for the same real dependency, not alternate behavior.
    Observations are the program-keyed raw rows described in section 6.2. A
    function asking for a single program instead receives that program's rows.
    """
    observations = inputs.get("observations", {P: raw_interface(w.wf.notes[P]).get("sessions", [])})
    rows = observations.get(P, []) if isinstance(observations, dict) else observations
    offered = {
        "store": w.store, "roles": w.roles, "seats": w.seats, "meta": w.meta, "room": w.room,
        "wf": w.wf, "workflowy": w.wf, "client": w.wf, "records": w.meta.feeds.get("records"),
        "workflowy_factory": lambda: w.wf,
        "program": P, "programs": [P], "scope": SCOPE, "now": NOW,
        "clock": lambda: NOW, "mail_send": w.mail.send, "mail": w.mail,
        "observations": observations, "mirror_observations": observations,
        "rows": rows, "mirror_rows": rows, "root_rows": rows,
        "root_note": w.wf.notes[P], "note": w.wf.notes[P],
        "primary": {"session": ADMIN, "title": "Manager-Session-381-a", "number": 381,
                    "sub_ordinal": "a", "page": MGR_DOCK, "dock_ap": MGR_DOCK},
        "manager_session": "381-a", "primary_session": ADMIN, "primary_page": MGR_DOCK,
        "primary_title": "Manager-Session-381-a",
        **inputs,
    }
    positional, keywords = [], {}
    for name, parameter in inspect.signature(function).parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if name not in offered:
            assert parameter.default is not parameter.empty, (
                f"The public {function.__name__} input {name!r} is not specified by the W4-A contract")
            continue
        if parameter.kind is parameter.POSITIONAL_ONLY:
            positional.append(offered[name])
        else:
            keywords[name] = offered[name]
    return run(function(*positional, **keywords))


def archive_note(rows, *, part=1, earlier=()):
    body = {"schema_version": 1 if part == 1 else 2, "program": P}
    if part > 1:
        body.update(part=part, earlier=list(earlier))
    body["sessions"] = rows
    return yaml.safe_dump({"conductor_sessions_archive": body}, sort_keys=False)


def setup_history(w, monkeypatch, tmp_path):
    """A pre-cutover root and two real-format archive parts, including legacy comments."""
    from engine.meta.feeds import MemoryRecords
    import oc_common
    histories = [
        legacy_row(1, C, state="stopped", report=REPORT, briefs="[ap:OLD001]", human_present=True),
        legacy_row(2, O, state="stopped", report="[ap:RP0002]", entry_action="seeded"),
        legacy_row(3, N, state="stopped", report="[ap:RP0003]", briefs=None),
    ]
    histories[1].pop("execution")
    histories[1]["opencode_session_id"] = O
    w.wf.notes[ARCH1] = archive_note(histories[:2])
    w.wf.notes[ARCH1] = w.wf.notes[ARCH1].replace(
        f"opencode_session_id: {O}",
        f"opencode_session_id: {O}  # model openai/gpt-6.1-sol variant max")
    w.wf.notes[ARCH2] = archive_note(histories[2:], part=2, earlier=[ARCH1])
    current = legacy_row(4, "ses_w4a_current_0004", dock_ap="[ap:COND04]",
                         record_dock_uuid="record-four", briefs=BRIEFS, report=None)
    reservation = legacy_row(5, None, state="registered")
    w.wf.notes[P] = root_note([current, reservation], archive=ARCH2)
    w.wf.names.update({ARCH1: "Conductor sessions archive",
                       ARCH2: "Conductor sessions archive · part 2",
                       MGR_DOCK: "Manager-Session-381-a"})
    w.wf.frozen.update((ARCH1, ARCH2))
    w.wf.allow_archive_reads = True
    records = MemoryRecords()
    records.roots[P] = {"id": "program-root", "name": w.wf.names[P], "note": w.wf.notes[P],
                        "registry": [*histories, current, reservation], "children": []}
    w.meta.feeds["records"] = records
    for sid in (C, O, N, current["execution"]["id"]):
        w.session(sid)
    w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381-a")
    with w.store.write("meta") as tx:
        row = index.program(w.store, P)
        index.put_program(tx, {**row, "registry": [*histories, current, reservation],
                               "conductor": current["execution"]["id"], "conductor_n": 4})
    config = tmp_path / "legacy-config.json"
    config.write_text(json.dumps({"manager_session": "381-a", "claude_backend": "max"}), encoding="utf-8")
    monkeypatch.setattr(oc_common, "CONFIG_PATH", config)
    original_children = w.wf.children

    async def children(handle):
        if handle == oc_common.MANAGER_SESSIONS_DOCK:
            return [{"uuid": MGR_DOCK, "name": "Manager-Session-381-a",
                     "note": f"execution: {ADMIN}\n"}]
        return await original_children(handle)

    w.wf.children = children
    return histories, current, config


def mirror(w, **inputs):
    module = production_module("engine.seats.mirror")
    return contract_call(required(module, "reconcile_mirror"), w, **inputs)


def assert_mirror(w, numbers):
    rows = raw_interface(w.wf.notes[P])["sessions"]
    assert len(rows) <= 2
    assert [int(r["number"]) for r in rows] == numbers
    assert "Unrelated prose stays whole." in w.wf.notes[P]
    return rows


def test_backfill_imports_root_and_archive_parts_idempotently(tmp_path, monkeypatch):
    """P2.1 / F9: all history, typed fields, explicit failures and post-cutover preservation."""
    backfill = production_module("engine.seats.tenures_backfill")
    for name in ("BackfillPlan", "BackfillResult", "plan_backfill", "apply_backfill", "verify_parity"):
        required(backfill, name)
    with world(tmp_path, monkeypatch) as w:
        histories, current, config = setup_history(w, monkeypatch, tmp_path)
        before_notes = dict(w.wf.notes)
        plan = contract_call(backfill.plan_backfill, w, config_path=config)
        assert count(plain(plan)["skipped_unbound"]) == 1
        assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0, "Planning is read-only"
        result = contract_call(backfill.apply_backfill, w, plan=plan, config_path=config)
        assert not (plain(result).get("errors") or ()), result
        stored = [r for r in w.rows() if r["scope"] == SCOPE]
        assert [r["number"] for r in stored] == [1, 2, 3, 4]
        for row in stored:
            assert (row["source"], row["version"], row["started_at"], row["ended_at"]) == (
                "backfill", 1, None, None)
            assert row["role"] == "conductor"
            assert row["state"] == ("open" if row["number"] == 4 else "ended")
            assert row["ending"] == (None if row["number"] == 4 else "unknown_backfill")
            assert row["authority"] == AUTH
        assert stored[0]["report_ap"] == REPORT and json.loads(stored[0]["briefs_json"]) == ["[ap:OLD001]"]
        assert stored[0]["human_present"] == 1
        assert (stored[1]["model"], stored[1]["variant"]) == ("openai/gpt-6.1-sol", "max")
        assert stored[1]["entry_action"] == "seeded" and json.loads(stored[2]["briefs_json"]) == []
        assert stored[-1]["dock_ap"] == "[ap:COND04]" and stored[-1]["record_dock_uuid"] == "record-four"
        assert stored[-1]["human_present"] == 0 and json.loads(stored[-1]["briefs_json"]) == BRIEFS
        primary = tenures.holder(w.store, w.roles, "primary")
        assert primary is not None, "Backfill must seed the current primary Manager"
        assert (primary.session, primary.title, primary.sub_ordinal) == (ADMIN, "Manager-Session-381-a", "a")
        assert w.wf.notes == before_notes and w.wf.writes == [], "Backfill never rewrites historical Workflowy"
        assert {ARCH1, ARCH2} <= set(w.wf.reads), "Every archive part must be read"
        parity = plain(contract_call(backfill.verify_parity, w, plan=plan, config_path=config))
        assert parity is True or (type(parity) is int and parity == 0) or (
            isinstance(parity, dict) and parity.get("ok") is True and not parity.get("mismatches")), parity
        snapshot = w.rows()
        contract_call(backfill.apply_backfill, w, plan=plan, config_path=config)
        assert w.rows() == snapshot
        # A later real CAS update and launch must not be clobbered by an old migration plan.
        tenures.set_report(w.store, SCOPE, "conductor", 4, "[ap:POST04]", expected_version=1)
        w.bind("ses_w4a_after_cutover", expect=4, number=6, source="launch")
        live = w.rows()
        contract_call(backfill.apply_backfill, w, plan=plan, config_path=config)
        assert w.rows() == live

    # A live older session, an unreadable newest session or a sealed program
    # cannot turn a historical row into an open tenure.
    for disposition in ("ended", "unknown", "sealed"):
        folder = tmp_path / disposition
        folder.mkdir()
        with world(folder, monkeypatch) as w:
            histories, current, config = setup_history(w, monkeypatch, folder)
            if disposition == "sealed":
                w.meta.feeds["records"].seals[P] = {
                    "outcome": "completed", "seal": "[ap:SEAL01]", "sealed_at": NOW * 1000}
            else:
                w.session(current["execution"]["id"], state=disposition)
            plan = contract_call(backfill.plan_backfill, w, config_path=config)
            contract_call(backfill.apply_backfill, w, plan=plan, config_path=config)
            imported = [row for row in w.rows() if row["scope"] == SCOPE]
            assert len(imported) == 4 and all(row["state"] == "ended" for row in imported)
            assert tenures.holder(w.store, w.roles, "conductor", scope=SCOPE) is None

    # Corrupt YAML, unreadable parts, invalid bindings and invalid report handles
    # are separate fail-closed inputs. The plan may report errors or raise them.
    for fault in ("corrupt_archive", "missing_archive", "invalid_binding", "invalid_report"):
        folder = tmp_path / fault
        folder.mkdir()
        with world(folder, monkeypatch) as w:
            setup_history(w, monkeypatch, folder)
            if fault == "corrupt_archive":
                w.wf.notes[ARCH1] = "conductor_sessions_archive: [not a mapping"
            elif fault == "missing_archive":
                del w.wf.notes[ARCH1]
            elif fault == "invalid_binding":
                w.wf.notes[ARCH1] = archive_note([{
                    **legacy_row(1, C), "execution": {"backend": "unrecognized", "id": C}}])
            else:
                w.wf.notes[ARCH1] = archive_note([legacy_row(1, C, report="not an AP handle")])
            failed = False
            diagnostic = ""
            try:
                plan = contract_call(backfill.plan_backfill, w)
                result = contract_call(backfill.apply_backfill, w, plan=plan)
                evidence = plain(result)
                failed = isinstance(evidence, dict) and bool(
                    evidence.get("errors") or evidence.get("error") or evidence.get("ok") is False)
                diagnostic = json.dumps(evidence, default=str).lower()
            except (ValueError, RuntimeError, OSError, KeyError, yaml.YAMLError) as error:
                assert str(error), "A failed migration must name its unreadable input"
                diagnostic = str(error).lower()
                failed = True
            assert failed, f"Backfill silently accepted {fault}"
            words = (("archive", ARCH1.lower()) if "archive" in fault else
                     ("binding", "backend", "unrecognized") if fault == "invalid_binding" else
                     ("report", "anchor", "not an ap"))
            assert any(word in diagnostic for word in words), (fault, diagnostic)
            assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0
            assert not w.wf.writes


def test_mirror_adoption_above_max_and_no_revival_of_retired_holder(tmp_path, monkeypatch):
    """P2.2 / F4 / F5: forward adoption is not permission to revive a retired holder."""
    production_module("engine.seats.mirror")
    with world(tmp_path, monkeypatch) as w:
        for sid in (C, O, N):
            w.session(sid)
        w.bind(C, expect=0)
        w.bind(O, expect=1)
        w.wf.notes[P] = root_note([legacy_row(3, N)])
        result = mirror(w, observations={P: [legacy_row(3, N)]})
        latest = tenures.holder(w.store, w.roles, "conductor", scope=SCOPE)
        assert (latest.number, latest.session, latest.source, latest.version) == (3, N, "workflowy_adopted", 1)
        assert latest.authority == AUTH and latest.briefs == tuple(BRIEFS)
        old = tenures.get(w.store, SCOPE, "conductor", 2)
        assert old.state == "ended" and old.ending == "handed_over"
        before = w.rows()
        # Both a retired row and an overwrite of the current number are conflicts.
        for hostile in (legacy_row(1, C), legacy_row(3, C)):
            w.wf.notes[P] = root_note([hostile])
            result = mirror(w, observations={P: [hostile]})
            assert "mirror_conflict" in json.dumps(plain(result), default=str), result
            assert w.rows() == before
            program = w.room.program(P, index_only=True)
            assert "mirror_conflict" in json.dumps(program["data"].get("problems"), default=str), program
            resolved = w.seats.resolve(SCOPE, meta=w.meta, index_only=True)
            assert resolved.status.value == "live" and resolved.session == N
        # The writer itself must enforce the same rule, not only the mirror's precheck.
        with pytest.raises(tenures.TenureConflict):
            w.bind(C, number=2, expect=3, source="workflowy_adopted")
        assert w.rows() == before


def test_root_mirror_bounded_two_rows_and_frozen_archive_untouched(tmp_path, monkeypatch):
    """P2.3: five handoffs never regrow the root or mutate frozen archive parts."""
    production_module("engine.seats.mirror")
    with world(tmp_path, monkeypatch) as w:
        w.wf.notes[ARCH1] = archive_note([legacy_row(1, C, state="stopped")])
        w.wf.frozen.add(ARCH1)
        archive = w.wf.notes[ARCH1]
        for number in range(1, 7):
            sid = f"ses_w4a_mirror_{number:04d}"
            w.session(sid)
            w.bind(sid, expect=number - 1)
            mirror(w, observations={P: raw_interface(w.wf.notes[P])["sessions"]})
            rows = assert_mirror(w, [1] if number == 1 else [number - 1, number])
            assert rules.row_session_id(rows[-1]) == sid
            assert rows[-1]["state"] in ("running", "open")
            if len(rows) == 2:
                assert rows[0]["state"] in ("stopped", "ended")
            assert w.wf.notes[ARCH1] == archive
            assert ARCH1 not in w.wf.reads
        tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=6, ending="ended")
        mirror(w, observations={P: []})
        assert_mirror(w, [5, 6])
        assert all(params["node_handle"] == P for _, _, params in w.wf.writes)


def test_mirror_repair_recovers_missing_root_line(tmp_path, monkeypatch):
    """P2.4 / F6: SQLite plus its notice survive a failed Workflowy edit."""
    production_module("engine.seats.mirror")
    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.bind(C, expect=0)
        mirror(w, observations={P: []})
        notice = f'An inherited open ask remains. Inspect oc.sh room program "{P}".'
        w.bind(O, expect=1, mail_send=w.mail.send, handover_notice=notice)
        committed = w.rows()
        w.wf.fail_edits = 1
        try:
            first = mirror(w, observations={P: []})
        except (RuntimeError, OSError):
            first = None
        assert w.rows() == committed
        assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:2",))[0][0] == 1
        assert_mirror(w, [1])
        mirror(w, observations={P: []})
        assert_mirror(w, [1, 2])
        assert w.rows() == committed
        assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:2",))[0][0] == 1
        writes = len(w.wf.writes)
        mirror(w, observations={P: raw_interface(w.wf.notes[P])["sessions"]})
        assert len(w.wf.writes) == writes, "An already canonical mirror requires no edit"
