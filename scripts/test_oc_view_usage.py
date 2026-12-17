"""The usage boom reads real SQLite fixtures, never live sessions, agents or meters."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

import oc_posture as posture
import oc_view
import oc_view_now
import oc_view_usage as usage
import program_cards
from usage_db_store import connect, upsert_call, upsert_session

END = datetime(2026, 11, 22, 10, 32, tzinfo=timezone.utc).timestamp()
START = END - 7200
FIRST, SECOND = "[ap:PROG01]", "[ap:PROG02]"


@pytest.fixture(autouse=True)
def local_titles(monkeypatch, tmp_path):
    from engine.state.schema import ensure as ensure_state
    from engine.store import Store

    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "no-registry.json"))
    st = Store.open(create=True)
    try:
        ensure_state(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, lifecycle, excluded_families) "
                "VALUES (?, 'full', 'Current project', ?, 'open', '[]')",
                (FIRST, START),
            )
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, lifecycle, excluded_families) "
                "VALUES (?, 'full', 'Archived project', ?, 'sealed', '[]')",
                (SECOND, START),
            )
    finally:
        st.close()
    monkeypatch.setattr(oc_view_now, "history_sources",
                        lambda: ({"PROG02": {"title": "Archived project", "conversations": 2, "trimmed": 2}},
                                 {"PROG01": {"title": "Current project", "kind": "full"}}, None))
    monkeypatch.setattr(program_cards, "ProgramCards",
                        lambda: SimpleNamespace(all=lambda cores: {}))


def seat(db, sid, root, **values):
    upsert_session(db, {"id": sid, "program_root": root, **values})


def call(db, sid, point, provider="anthropic", usd=None, *, at=START, credits=None):
    upsert_call(db, {"id": f"{sid}/{point}", "session_id": sid, "timestamp": at, "provider": provider,
                     "api_proxy_usd": usd, "glm_credits": credits,
                     "billing_account": "third" if provider == "anthropic" else "main",
                     "billing_evidence": "annual OAuth" if provider == "anthropic" else None})


def meter(db, provider, window, times, *, account="main", unit="percent", limit=100, raw="{}"):
    db.executemany(
        "INSERT INTO quota_readings(id, observed_at, sampled_at, provider, account, window, unit, "
        "limit_value, used_percent, resets_at, status, raw) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(f"{provider}:{at}", at, at, provider, account, window, unit, limit, pct, END + 36000, "ok", raw)
         for at, pct in times])


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "usage.sqlite"
    with closing(connect(path)) as db, db:
        db.executemany("INSERT INTO programs (id, name, unit_kind) VALUES (?, ?, 'program')",
                       [(FIRST, "PROGRAM · Old title"), (SECOND, SECOND)])
        seat(db, "worker", FIRST, stamp_row="IMPL.repair")
        seat(db, "author", FIRST, stamp_row="PROMPT_AUTHOR")
        seat(db, "audit", FIRST, seat_role="quick worker", stamp_row="AUDIT_IMPL.findings")
        seat(db, "cc-cond", FIRST, seat_role="Conductor", conductor_number=1, first_call=START - 3600,
             metadata='{"launched_by":"cc-fork"}', launched_by="cc-fork")
        seat(db, "cc-fork", "job:manager:cc-manager:cc-fork", stamp_launcher="oc_seat.forklift",
             stamp_row="FORKLIFT.seed_launch")
        seat(db, "fork-helper", "job:manager:cc-manager:cc-fork", seat_role="helper")
        seat(db, "ses-fork", "job:manager:cc-manager:ses-fork", stamp_launcher="oc_seat.forklift")
        seat(db, "ses-cond", SECOND, seat_role="Conductor", conductor_number=1, first_call=END + 1)
        db.execute("INSERT INTO turns(id, session_id, at, kind, kind_source, sender, sender_kind, absorbed) "
                   "VALUES('birth','ses-cond',?,'launch','stamp','ses-fork','fork','first')", (END + 1,))
        seat(db, "plain-fork", "job:manager:cc-manager:plain-fork")
        seat(db, "manager", "manager:cc-manager")
        seat(db, "alloc-old", "job:manager-label:317:[ap:4KTEAO]")
        seat(db, "alloc-now", "job:manager-label:319:[ap:DMSHD5]")
        seat(db, "inbox", "job:manager-label:319:[ap:HL3H4P]")
        seat(db, "boom", "job:manager-label:319:[ap:BBBBBB]", stamp_launcher="oc_view.answer")
        seat(db, "boom-stamped", "lane:boom", stamp_row="MGR_TOOL.boom", title="Retitled boom")
        for sid, usd in {"cc-cond": 10, "worker": 2, "author": 3, "audit": 1, "cc-fork": 1, "fork-helper": 0.5,
                         "ses-fork": 4, "plain-fork": 3, "manager": 2, "alloc-old": 0.5, "alloc-now": 0.5,
                         "boom": 1, "boom-stamped": 1}.items():
            call(db, sid, "inside", usd=usd)
        call(db, "cc-cond", "calibration-only", usd=5, at=START - 1)
        call(db, "cc-cond", "outside", usd=500, at=END)
        call(db, "worker", "final", usd=1, at=END - 0.25)
        call(db, "worker", "go", "opencode-go", 0.03125)
        call(db, "worker", "glm", "zai-coding-plan", credits=1400)
        call(db, "worker", "chatgpt", "openai", 5)
        call(db, "inbox", "glm", "zai-coding-plan", credits=700)
        call(db, "unknown", "unpriced", None)
        call(db, "different-provider", "usd", "moonshotai", 0.125)
        meter(db, "claude", "weekly", [(END - 21600, 10), (END, 18), (END + 60, 80)], account="third")
        meter(db, "ledger", "monthly", [(END - 21600, 4), (END, 12)], account="go",
              raw='{"provider_data":{"opencode_providers":["opencode-go"]}}')
        meter(db, "zai", "weekly", [(END, 70)], unit="credits", limit=140_000)
        db.execute("INSERT INTO builds(started_at, completed_at, since, until) VALUES (?, ?, ?, ?)",
                   (END + 2, END + 3, START, END + 1))
    return path


def read_report(path, program=None):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return usage.build_usage(db, START, END, program)


def test_window_reconciles_every_ledger_row_and_uses_shared_calibration(ledger):
    report = read_report(ledger)
    totals = report["window_total"]
    with closing(connect(ledger)) as db:
        calls, usd, credits = db.execute("SELECT count(*), sum(api_proxy_usd), sum(glm_credits) FROM calls "
                                         "WHERE timestamp>=? AND timestamp<?", (START, END)).fetchone()
    assert report["ledger"] == {"newest_call": "2026-11-22T10:32:00Z",
                                "newest_call_in_window": "2026-11-22T10:31:59.750000Z",
                                "build_through": "2026-11-22T10:32:01Z", "build_interval_minutes": 15}
    assert totals["total"]["calls"] == calls == sum(row["total"]["calls"] for row in report["rows"])
    assert totals["total"]["api_proxy_usd"] == pytest.approx(usd)
    assert totals["total"]["glm_credits"] == pytest.approx(credits)
    assert totals["total"]["unpriced_calls"] == 1
    for family, cost in totals["families"].items():
        assert cost["calls"] == sum(row["families"].get(family, {}).get("calls", 0) for row in report["rows"])
        for key in ("api_proxy_usd", "glm_credits", "points"):
            assert (cost[key] or 0) == pytest.approx(
                sum(row["families"].get(family, {}).get(key) or 0 for row in report["rows"]))
    assert totals["families"]["claude"]["points"] is None
    assert totals["families"]["go"]["points"] is None
    assert totals["families"]["go"]["usd_without_points"] == pytest.approx(0.03125)
    assert totals["families"]["glm"]["points"] is None
    assert totals["families"]["glm"]["credits_without_points"] == pytest.approx(2100.0)
    assert totals["families"]["chatgpt"]["usd_without_points"] == pytest.approx(5)
    assert totals["families"]["provider:moonshotai"]["calls"] == 1


def test_recorded_forklift_links_and_readable_lanes(ledger):
    report = read_report(ledger)
    rows = {r["program"] or r["lane"]: r for r in report["rows"]}
    assert {k: r["title"] for k, r in rows.items()} == {
        FIRST: "Current project", SECOND: "Archived project", "forks": "Forks and forklifts",
        "managers": "Manager conversations", "allocator": "Allocator agent", "inbox": "Inbox agent",
        "boom": "Boom seats", "unattributed": "Unattributed",
    }
    assert rows[FIRST]["families"]["claude"]["api_proxy_usd"] == pytest.approx(18.5)
    assert rows[SECOND]["families"]["claude"]["api_proxy_usd"] == pytest.approx(4)
    assert rows["forks"]["total"]["api_proxy_usd"] == pytest.approx(3)
    assert rows["allocator"]["total"]["calls"] == rows["boom"]["total"]["calls"] == 2
    assert report["forklift_attribution"]["forks"] == 2
    assert report["forklift_attribution"]["total"]["calls"] == 3
    assert report["rows"][0]["program"] == FIRST


def test_ambiguous_links_resume_only_rows_and_unstamped_senders_stay_in_the_fork_lane(ledger):
    with closing(connect(ledger)) as db, db:
        seat(db, "second-birth", SECOND, seat_role="Conductor", conductor_number=1, first_call=START,
             stamp_launcher="oc_quick", metadata='{"launched_by":"cc-fork"}', launched_by="cc-fork")
        seat(db, "not-a-birth", SECOND, seat_role="Conductor", conductor_number=2, first_call=START,
             stamp_launcher="oc_launch.resume", metadata='{"launched_by":"plain-fork"}', launched_by="plain-fork")
        seat(db, "no-success", SECOND, seat_role="Conductor", conductor_number=1, stamp_launcher="oc_quick",
             metadata='{"launched_by":"plain-fork"}', launched_by="plain-fork")
        db.execute("INSERT INTO turns(id, session_id, at, kind, kind_source, sender, sender_kind, absorbed) "
                   "VALUES('guessed','cc-cond',?,'launch','wording','plain-fork','fork','first')", (START,))
    report = read_report(ledger)
    assert report["forklift_attribution"]["forks"] == 1
    assert next(r for r in report["rows"] if r["lane"] == "forks")["total"]["calls"] == 3


def test_boom_dispatches_usage_json_and_program_roles_without_live_reads(ledger, monkeypatch, capsys):
    monkeypatch.setattr(oc_view_now, "run_now", lambda *_: pytest.fail("usage must not enter the NOW view"))
    original = read_report(ledger)
    with pytest.raises(SystemExit) as result:
        oc_view.main(["--json", "--usage", "--db", str(ledger), "--since", "2h",
                      "--until", "2026-11-22T05:32:00-05:00", "--program", "[ap:prog01]"])
    assert result.value.code == 0
    capture = capsys.readouterr()
    assert capture.err == ""
    report = json.loads(capture.out)
    assert report["schema"] == "oc-view-usage/1"
    assert report["window"] == {"since": "2026-11-22T08:32:00Z", "until_exclusive": "2026-11-22T10:32:00Z"}
    assert report["window_total"] == original["window_total"]
    assert report["selection"]["program"] == FIRST
    assert report["selection"]["filtered_calls"] + report["shown"]["total"]["calls"] == \
        report["window_total"]["total"]["calls"]
    assert len(report["rows"]) == 1
    assert {group: value["total"]["calls"] for group, value in report["role_groups"].items()} == {
        "Conductor": 1, "helper": 1, "not recorded": 7, "quick worker": 1,
    }
    text = usage.render(report)
    assert "Current project [ap:PROG01]" in text and "Manager conversations" not in text
    assert "**Selected total**" in text and "**Window total**" in text and "| Role |" in text


@pytest.mark.parametrize("flags, message", [
    (["--since", "2026-11-22T07:00"], "Timestamps need a timezone"),
    (["--since", "0h"], "--since must precede --until"),
    (["--program", "not a handle"], "--program expects a program handle"),
])
def test_cli_reports_bad_window_or_handle(flags, message, capsys):
    with pytest.raises(SystemExit) as error:
        usage.run_usage(["--usage", *flags])
    assert error.value.code == 2
    assert message in capsys.readouterr().err


def test_empty_window_and_missing_ledger_are_distinct(tmp_path, capsys):
    path = tmp_path / "empty.sqlite"
    with pytest.raises(SystemExit) as error:
        usage.run_usage(["--usage", "--db", str(path)])
    assert error.value.code == 2
    assert not path.exists()
    assert "cannot read usage ledger" in capsys.readouterr().err
    with closing(connect(path)):
        pass
    assert usage.run_usage(["--usage", "--db", str(path)]) == 0
    assert "No recorded calls in this window" in capsys.readouterr().out


def test_forklift_programs_direct_exact_join_and_conflict_exclusion(tmp_path):
    """A6 Proposal 1: direct coverage of oc_view_usage.forklift_programs on real SQLite usage_db_store."""
    path = tmp_path / "forklift.sqlite"
    with closing(connect(path)) as db, db:
        assert usage.forklift_programs(db, set()) == {}
        # 1. Exact join via Conductor #1 recorded launched_by.
        seat(db, "cc-cond-1", FIRST, seat_role="Conductor", conductor_number=1,
             first_call=START, launched_by="cc-fork-1")
        # 2. Exact join via stamped launch turn from a fork sender.
        seat(db, "ses-cond-2", SECOND, seat_role="Conductor", conductor_number=1, first_call=START)
        db.execute(
            "INSERT INTO turns(id, session_id, at, kind, kind_source, sender, sender_kind, absorbed) "
            "VALUES('t-stamp','ses-cond-2',?,'launch','stamp','ses-fork-2','fork','first')",
            (START,),
        )
        # 3. Resume-only row, missing first_call, and unstamped wording turn must not attribute.
        seat(db, "cc-resume", SECOND, seat_role="Conductor", conductor_number=2,
             first_call=START, stamp_launcher="oc_launch.resume", launched_by="fork-resume")
        seat(db, "cc-nocall", SECOND, seat_role="Conductor", conductor_number=1,
             stamp_launcher="oc_quick", launched_by="fork-nocall")
        seat(db, "cc-wording", FIRST, seat_role="Conductor", conductor_number=1, first_call=START)
        db.execute(
            "INSERT INTO turns(id, session_id, at, kind, kind_source, sender, sender_kind, absorbed) "
            "VALUES('t-word','cc-wording',?,'launch','wording','fork-wording','fork','first')",
            (START,),
        )
        # 4. Ambiguous multi-program fork and conflicting launcher vs sender stay excluded.
        seat(db, "cc-amb-1", FIRST, seat_role="Conductor", conductor_number=1,
             first_call=START, launched_by="fork-amb")
        seat(db, "cc-amb-2", SECOND, seat_role="Conductor", conductor_number=1,
             first_call=START, launched_by="fork-amb")
        seat(db, "cc-conf", FIRST, seat_role="Conductor", conductor_number=1,
             first_call=START, launched_by="fork-conf-a")
        db.execute(
            "INSERT INTO turns(id, session_id, at, kind, kind_source, sender, sender_kind, absorbed) "
            "VALUES('t-conf','cc-conf',?,'launch','stamp','fork-conf-b','fork','first')",
            (START,),
        )

    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        result = usage.forklift_programs(
            db,
            {
                "cc-fork-1", "ses-fork-2", "fork-resume", "fork-nocall",
                "fork-wording", "fork-amb", "fork-conf-a", "fork-conf-b",
            },
        )
    assert result == {"cc-fork-1": FIRST, "ses-fork-2": SECOND}
