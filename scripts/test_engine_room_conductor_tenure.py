"""W1-F2b P1: real SQLite tenure identity, independent of runtime and liveness.

The six-column registry is seeded through its owner. No projection or identity
predicate is replaced: Room and Meta must supply every asserted field themselves.
"""
from __future__ import annotations

import ast
from contextlib import closing
from pathlib import Path

from engine.meta import Meta, index, rules
from engine.room import Room
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


PROGRAM = "[ap:TE5SN4]"
SCRIPTS = Path(__file__).resolve().parent


def session_row(sid, *, program=PROGRAM, number=72, kind="conductor",
                role="conductor", phase="running", parent=None, labels=None):
    """Typed launch facts plus a constructor-valid card, never a title heuristic."""
    labels = {"program": program, "registry_n": number, **(labels or {})}
    if kind is not None:
        labels.setdefault("kind", kind)
    card = make_card1(
        sid, program=program, parent=parent, role=role, labels=labels, phase=phase,
        lifetime_class="conductor" if kind in ("conductor", "fork") or labels.get("standing_role") == "conductor"
        else "job",
    )
    return {
        "id": sid, "backend": rules.backend_of(sid), "program": program,
        "parent": parent, "conductor": parent, "kind": kind, "role": role,
        "created": T0 - 300, "recency": T0 - 10, "title": "Fixture session",
        "facts": {"card1": card, "labels": labels, "metadata": labels},
    }


def expected_identity(program, number, *, current=True, conductor=True, bound=True, kind="conductor"):
    return {
        "tenure": {
            "role": "conductor", "scope": f"program:{program}", "number": number,
            # W4-A: the authority's ``seats_tenures.sub_ordinal`` is TEXT and is read verbatim; no seed gives one here.
            "sub_ordinal": "", "current": current,
        } if bound and conductor else None,
        "conductor_n": number, "is_conductor": conductor,
        "kind": "conductor" if conductor else kind,
    }


def identity_errors(actual, expected, label):
    """Collect all missing fields so each real boundary is exercised on the red pin."""
    errors = []
    for key, wanted in expected.items():
        if key not in actual:
            errors.append(f"{label}: missing {key}")
        elif actual[key] != wanted or (
            key == "is_conductor" and actual[key] is not wanted
        ):
            errors.append(f"{label}: {key} is {actual[key]!r}; expected {wanted!r}")
        if key == "tenure" and isinstance(wanted, dict) and isinstance(actual.get(key), dict):
            if actual[key].get("current") is not wanted["current"]:
                errors.append(f"{label}: tenure.current is not the expected boolean")
            if type(actual[key].get("number")) is not int or type(actual[key].get("sub_ordinal")) is not str:
                errors.append(f"{label}: tenure number must be an int and sub_ordinal the authority's text")
    if "bound" in actual or isinstance(actual.get("tenure"), dict) and "bound" in actual["tenure"]:
        errors.append(f"{label}: fabricated bound key")
    return errors


def room_over(store):
    return Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


def test_room_session_projects_conductor_tenure_across_three_backends():
    claude, opencode, neon = ("cc-00000000-0000-4000-8000-000000000070", "ses_bound071",
                              "agy-00000000-0000-4000-8000-000000000072")
    stopped, older = "cc-00000000-0000-4000-8000-000000000085", "ses_older082"
    presync = "agy-00000000-0000-4000-8000-000000000069"
    stopped_program, presync_program = "[ap:STOP01]", "[ap:PRESYN]"
    rows = [
        session_row(claude, number=70),
        session_row(opencode, number=71),
        session_row(neon, kind=None, role="worker",
                    labels={"standing_role": "conductor", "row": "CONDUCTOR"}),
        session_row(older, program=stopped_program, number=82),
        session_row(stopped, program=stopped_program, number=85, phase="gone"),
        session_row(presync, program=presync_program, number=69, kind=None, role="worker",
                    labels={"standing_role": "conductor", "row": "CONDUCTOR"}),
    ]
    assert rules.is_conductor_session({
        **rows[-1]["facts"], "id": presync, "role": "worker", "backend": "antigravity",
    }), "The pre-sync fixture must be a typed Conductor before registry binding"
    tenures = [
        {"program": PROGRAM, "number": n, "session": sid, "state": "running", "since": None, "until": None}
        for n, sid in ((70, claude), (71, opencode), (72, neon))
    ] + [
        {"program": PROGRAM, "number": 99, "session": None, "state": "registered"},
        {"program": stopped_program, "number": 82, "session": older, "state": "stopped"},
        {"program": stopped_program, "number": 85, "session": stopped, "state": "stopped"},
    ]
    programs = [{"handle": p, "kind": "full"} for p in (PROGRAM, stopped_program, presync_program)]
    expected = {
        claude: expected_identity(PROGRAM, 70, current=False),
        opencode: expected_identity(PROGRAM, 71, current=False),
        neon: expected_identity(PROGRAM, 72),
        older: expected_identity(stopped_program, 82, current=False),
        stopped: expected_identity(stopped_program, 85),
        presync: expected_identity(presync_program, 69, bound=False),
    }
    with closing(make_meta_store(sessions=rows, programs=programs, tenures=tenures)) as store:
        columns = set(store.read("SELECT * FROM seats_tenures LIMIT 1")[0].keys())
        rows = index.tenures_for(store, PROGRAM)
        assert columns and all(columns <= set(row) for row in rows)
        assert {(row["number"], row["session"]) for row in rows} == {(70, claude), (71, opencode), (72, neon)}
        room = room_over(store)
        statements = []
        store.db.set_trace_callback(statements.append)
        batches = {"Room.sessions": room.sessions(limit=100)["items"]}
        for program in (PROGRAM, stopped_program, presync_program):
            answer = room.program(program, sessions=True, index_only=True, limit=100)
            assert answer["ok"], answer
            batches[f"Room.program {program}"] = answer["items"]
        errors = []
        for sid, wanted in expected.items():
            answer = room.session(sid, index_only=True)
            assert answer["ok"], answer
            errors.extend(identity_errors(answer["data"], wanted, f"Room.session {sid}"))
            for boundary, items in batches.items():
                if boundary.startswith("Room.program") and boundary != f"Room.program {answer['data']['program']}":
                    continue
                by_id = {item["id"]: item for item in items}
                assert sid in by_id, f"The seeded member disappeared at {boundary}: {sid}"
                errors.extend(identity_errors(by_id[sid], wanted, f"{boundary} {sid}"))
        assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "BEGIN"))
                       for sql in statements), "Tenure projection must remain a read-only question"
        assert not errors, "\n".join(errors)


def test_conductor_fork_never_promoted_and_preserves_base_conductor_n():
    base, fork = "agy-00000000-0000-4000-8000-000000000072", "agy-00000000-0000-4000-8000-000000000099"
    rows = [
        session_row(base, kind=None, role="worker", labels={"standing_role": "conductor"}),
        session_row(fork, kind="fork", role="worker", parent=base,
                    labels={"fork_source": "conductor", "conductor_n": 72, "fork": True}),
    ]
    with closing(make_meta_store(
        sessions=rows, programs=[{"handle": PROGRAM, "kind": "full"}],
        tenures=[{"program": PROGRAM, "number": 72, "session": base, "state": "running"}],
    )) as store:
        room = room_over(store)
        wanted = expected_identity(PROGRAM, 72, conductor=False, bound=False, kind="fork")
        errors = []
        for label, items in (
            ("Room.session", [room.session(fork, index_only=True)["data"]]),
            ("Room.sessions", room.sessions(limit=20)["items"]),
            ("Room.program", room.program(PROGRAM, sessions=True, index_only=True)["items"]),
        ):
            actual = next(item for item in items if item["id"] == fork)
            errors.extend(identity_errors(actual, wanted, label))
        assert not errors, "\n".join(errors)


def test_batch_sessions_reads_program_tenures_once_no_n_plus_one(monkeypatch):
    programs = (PROGRAM, "[ap:BATCH2]")
    rows, tenures, expected = [], [], {}
    for p_index, program in enumerate(programs):
        for offset, prefix in enumerate(("cc-", "ses_", "agy-")):
            number = 70 + offset
            sid = (f"{prefix}batch{p_index}{offset:02d}" if prefix == "ses_"
                   else f"{prefix}00000000-0000-4000-8000-{p_index * 10 + offset:012d}")
            rows.append(session_row(
                sid, program=program, number=number, kind=None if prefix == "agy-" else "conductor",
                role="worker" if prefix == "agy-" else "conductor",
                labels={"standing_role": "conductor", "row": "CONDUCTOR"},
            ))
            tenures.append({"program": program, "number": number, "session": sid, "state": "running"})
            expected[sid] = expected_identity(program, number, current=number == 72)
    with closing(make_meta_store(
        sessions=rows, programs=[{"handle": p, "kind": "full"} for p in programs], tenures=tenures,
    )) as store:
        real_tenures, real_grouped, calls, grouped = index.tenures_for, index.tenures_by_program, [], []

        def counted(given_store, program):
            calls.append(program)
            return real_tenures(given_store, program)

        def counted_grouped(given_store):
            grouped.append(None)
            return real_grouped(given_store)

        monkeypatch.setattr(index, "tenures_for", counted)
        monkeypatch.setattr(index, "tenures_by_program", counted_grouped)
        room = room_over(store)
        errors = []
        for boundary, read in (
            ("Meta.sessions", lambda: {sid: vars(view) for sid, view in room.meta.sessions(expected).items()}),
            ("Room.sessions", lambda: {item["id"]: item for item in room.sessions(limit=20)["items"]}),
        ):
            calls.clear()
            grouped.clear()
            actual = read()
            # No N+1 across either generation: a batch spanning several programs takes ONE grouped read of every
            # program's tenures (P0 #3) and never falls back to per-program reads; a batch of one program reads its
            # own tenures exactly once (W1-F2b).
            assert grouped == [None] and not calls, (
                f"{boundary} must read a multi-program batch's tenures in one grouped read, never per program; "
                f"got grouped={len(grouped)} per-program={calls!r}"
            )
            assert set(actual) == set(expected)
            for sid, wanted in expected.items():
                errors.extend(identity_errors(actual[sid], wanted, f"{boundary} {sid}"))
        assert not errors, "\n".join(errors)


def test_antigravity_wire_role_untouched_and_codebook_workers_stay_workers():
    launch_source = (SCRIPTS / "oc_launch.py").read_text(encoding="utf-8")
    assert 'rec.get("role") == "worker"' in launch_source
    wire_tree = ast.parse((SCRIPTS / "claude_headless" / "antigravity.py").read_text(encoding="utf-8"))
    launches = [node for node in ast.walk(wire_tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "launch"]
    assert any(
        any(arg.arg == "role" and isinstance(default, ast.Constant) and default.value == "worker"
            for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults))
        for node in launches
    ), "The Neon wire launch role must stay worker"
    rows = []
    for n, stamp in enumerate(("RECON_FALLBACK", "IMPL.code", "MGR_TOOL.desk_report", "worker", "helper")):
        kind = "helper" if stamp == "helper" else "desk_report" if stamp == "MGR_TOOL.desk_report" else "worker"
        rows.append(session_row(
            f"agy-00000000-0000-4000-8000-{n:012d}", kind=kind, role=stamp,
            labels={"row": stamp, "kind": kind, "conductor_n": 72},
        ))
    with closing(make_meta_store(sessions=rows, programs=[{"handle": PROGRAM, "kind": "full"}])) as store:
        actual = room_over(store).sessions(limit=20)["items"]
        assert len(actual) == len(rows)
        errors = []
        for item in actual:
            errors.extend(identity_errors(item, {
                "is_conductor": False, "tenure": None, "kind": next(r["kind"] for r in rows if r["id"] == item["id"]),
            }, item["id"]))
        assert not errors, "\n".join(errors)
