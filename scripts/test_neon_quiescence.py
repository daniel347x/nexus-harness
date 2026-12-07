"""Account-switch quietness covers both host records and independent native processes."""
import json

import pytest

import oc_backend
import oc_neon_close as nc
from test_oc_neon_close import FakeHost, Log, card


def native(count, sessions=None):
    return {"ok": True, "count": count, "sessions": sessions or []}


def test_quiet_requires_both_populations_to_be_zero():
    reading = nc.quiescence(cards={}, processes=native(0), clock=lambda: 1800000000)
    assert reading["ok"] is True and reading["quiet"] is True
    assert reading["hostOpen"] == reading["nativeProcesses"] == 0
    assert reading["readAt"] == 1800000000000


def test_every_standing_and_programless_host_record_counts_even_if_nothing_is_close_eligible():
    cards = {
        "agy-once-over": card("agy-once-over", program=None),
        "agy-inbox": card("agy-inbox", program=None, labels={"standing_role": "inbox", "kind": "seat"}),
        "agy-unattached": card("agy-unattached", program=None, owner="unknown"),
        "agy-gone": card("agy-gone", owner="gone"),
    }
    reading = nc.quiescence(cards=cards, processes=native(0))
    assert reading["quiet"] is False and reading["hostOpen"] == 3
    assert reading["programless"] == 3 and reading["standing"] == 1
    assert {row["execution_id"] for row in reading["hostSessions"]} == {
        "agy-once-over", "agy-inbox", "agy-unattached"}


def test_gone_owner_cannot_hide_a_card_that_still_reports_occupied():
    reading = nc.quiescence(cards={"agy-limbo": card("agy-limbo", owner="gone", occupied=True)},
                            processes=native(0))
    assert reading["quiet"] is False and reading["hostOpen"] == 1


def test_detached_unlabelled_native_process_prevents_quiet_even_with_no_host_records():
    reading = nc.quiescence(cards={}, processes=native(1, [{"pid": 41, "execution_id": None}]))
    assert reading["quiet"] is False and reading["hostOpen"] == 0 and reading["nativeProcesses"] == 1
    assert reading["processes"] == [{"pid": 41, "execution_id": None}]


@pytest.mark.parametrize("processes", [
    {"ok": False, "error": "Process table unavailable"}, {"ok": True}, {"ok": True, "count": False},
])
def test_unreadable_native_evidence_is_never_a_zero(processes):
    reading = nc.quiescence(cards={}, processes=processes)
    assert reading["ok"] is False and reading["quiet"] is None
    assert reading["nativeProcesses"] is None and reading["errors"]


def test_host_failure_is_unknown_even_with_zero_processes(monkeypatch):
    monkeypatch.setattr(nc.oc_agy, "connect",
                        lambda **kw: (_ for _ in ()).throw(oc_backend.SeatError("Host unavailable")))
    reading = nc.quiescence(processes=native(0))
    assert reading["ok"] is False and reading["quiet"] is None and reading["hostOpen"] is None
    assert "Host census unavailable" in reading["errors"][0]


def test_host_census_still_uses_all_stored_pages_not_program_or_class_selectors():
    cards = [card("agy-inbox", program=None, labels={"standing_role": "inbox"}),
             card("agy-fleet", program=None), card("agy-unknown", owner="unknown")]
    host = FakeHost([{"version": 1, "has_more": True, "rows": cards[:1]},
                     {"version": 2, "has_more": False, "rows": cards[1:]}])
    stored = nc.census(host, Log(), sleep=lambda _: None)
    reading = nc.quiescence(cards=stored, processes=native(0))
    assert reading["hostOpen"] == 3 and reading["quiet"] is False
    assert all(params.get("operation") == "changes" for _, params in host.calls)
    assert all("program" not in params and "role" not in params for _, params in host.calls)


@pytest.mark.parametrize("quiet, code", [(True, 0), (False, 1), (None, 3)])
def test_quiesce_cli_is_read_only_and_uses_typed_quietness(tmp_path, monkeypatch, capsys, quiet, code):
    reading = {"schemaVersion": 1, "ok": quiet is not None, "quiet": quiet}
    monkeypatch.setattr(nc, "quiescence", lambda: reading)
    monkeypatch.setattr(nc, "STATE_DIR", tmp_path / "must not exist")
    monkeypatch.setattr(nc.oc_agy, "close", lambda *a, **kw: pytest.fail("No close"))
    assert nc.main(["--quiesce", "--json"]) == code
    assert json.loads(capsys.readouterr().out) == reading
    assert not nc.STATE_DIR.exists()
    with pytest.raises(SystemExit):
        nc.main(["--quiesce", "--apply"])


def test_all_machine_quiesce_uses_the_existing_native_counter(tmp_path):
    folder = tmp_path / "41"
    folder.mkdir()
    (folder / "cmdline").write_bytes(b"/bin/agy\0acp\0")
    (folder / "environ").write_bytes(b"")
    host = FakeHost([{"version": 1, "has_more": False, "rows": []}])
    reading = nc.quiescence(host=host, proc=tmp_path)
    assert reading["quiet"] is False and reading["nativeProcesses"] == 1
    assert reading["processes"][0]["execution_id"] is None


def test_quiesce_process_count_does_not_wait_for_optional_host_names(tmp_path, monkeypatch):
    folder = tmp_path / "41"
    folder.mkdir()
    (folder / "cmdline").write_bytes(b"/bin/agy\0acp\0")
    (folder / "environ").write_bytes(b"AGY_CONTEXT_EXECUTION_ID=agy-11111111-2222-4333-8444-555555555555\0")
    monkeypatch.setattr(nc, "fresh_card", lambda *a: pytest.fail("No optional name lookup"))
    reading = nc.quiescence(cards={}, proc=tmp_path)
    assert reading["nativeProcesses"] == 1 and reading["quiet"] is False
