"""The former seat-cutoff cohorts now run inside the single lifecycle look."""
from test_oc_lifecycle import (
    NOW, _desk_items, _pass, _passed, _row, _seed,
    lifecycle, store, external,
)


def test_stuck_holder_replacement_is_the_first_rule(lifecycle, store, external):
    _seed(
        store, "ses_stuck_desk", engine="opencode", role="standing",
        seat="role:desk", activity=NOW - 20000,
    )
    _passed(store, "ses_stuck_desk", to="role:desk", at=NOW - 4000)
    _pass(lifecycle, store)
    assert external.replacements == [("desk", "ses_stuck_desk", "job:oc-lifecycle")]
    assert external.stops == []
    assert len(_desk_items(store, "seat-cutoff:ses_stuck_desk")) == 1


def test_fresh_f5_checkin_prevents_holder_replacement(lifecycle, store, external):
    _seed(
        store, "ses_checked_in", engine="opencode", role="standing",
        seat="role:allocator", activity=NOW,
    )
    _passed(store, "ses_checked_in", to="role:allocator", at=NOW - 4000)
    with store.write("supervision") as tx:
        tx.execute(
            """INSERT INTO session_supervision(
                session, deadline_n, auto_resume_on_mail, last_checkin_at
            ) VALUES ('ses_checked_in', 0, 0, ?)""",
            (NOW - 10,),
        )
    _pass(lifecycle, store)
    assert external.replacements == [] and external.stops == []


def test_desk_run_cutoff_requires_an_unseated_row(lifecycle, store, external):
    _seed(
        store, "ses_unseated", engine="opencode", role="desk-run",
        activity=NOW, started=NOW - 3600,
    )
    _seed(
        store, "ses_seated", engine="opencode", role="desk-run",
        seat="program:[ap:TEST01]", activity=NOW, started=NOW - 3600,
    )
    _pass(lifecycle, store)
    assert external.stops == ["ses_unseated"]
    assert _row(store, "ses_seated")["live_state"] == "running"
    assert len(_desk_items(store, "seat-cutoff:ses_unseated")) == 1
