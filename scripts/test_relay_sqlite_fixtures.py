"""Test-only SQLite relay fixtures: seeded typed rows and one fixture-owned ``RelayRun``.

The relay's production authority is the normalized ``relay_*`` schema in ``engine.sqlite3``.  The legacy contract
tests used to write a whole ``relay-series/1`` JSON dict with ``SeriesStore.locked()`` / ``_save()`` and then mutate
it with ``update(lambda state: ...)``.  Under the typed authority a test does two things instead:

- **Seed** a normalized series record through the quarantined importer
  (``engine.relay.migrate._plan_series`` then ``_apply``) into an isolated, migrated ``Store``.  The record is the
  same legacy-shaped dict ``R.validate_start(...)`` returns, so a test can build exactly the synthetic state it
  needs without touching disk JSON or a lock journal.
- **Submit** live facts through the same ``RelayStore`` methods production uses: a worker's landing is
  ``RelayStore.record_handup`` (``submit_handup`` below), and each live test-only mutation (a ruling, a cancel, a
  released dead owner, a worktree or base correction) is a named typed write, never a whole-state rewrite.

``RelayFixture`` wraps the real ``oc_relay.RelayRun`` (``.series`` / ``.store`` / ``.writer`` / ``.read()``) and adds
only the test surface production deliberately does not have: ``.seed()``, ``.reset()``, ``.snapshot()`` and a few
named setup writes.  Nothing here is a compatibility shim: no code in ``oc_relay`` imports this module, and every
fixture value is still written through ``RelayStore`` / the one import transaction.

This module is shared test support.  The piece-check test files import it read-only; it owns no assertions.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

import oc_relay as R

STAMP = 1_760_000_000.0
SERIES = "[ap:SERIES]"
PROGRAM = "[ap:PROG]"

# The typed child tables in delete order: piece checks RESTRICT their pieces, so they go before them.
_CHILD_TABLES = (
    "relay_leg_refs", "relay_leg_handups", "relay_leg_attempts", "relay_evaluations",
    "relay_unstarted_legs", "relay_piece_checks", "relay_piece_check_phases",
    "relay_work_order_items", "relay_audits", "relay_test_runs", "relay_acceptance_recordings",
    "relay_series_orders", "relay_standing_lines", "relay_legs", "relay_pieces",
)


def engine_root(tmp_path, monkeypatch) -> Path:
    """Point ``OC_ENGINE_DIR`` at a private folder for one test and return that folder."""
    root = Path(tmp_path) / "engine"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(root))
    return root


def open_store(root=None):
    """Open a private engine store with the relay schema applied (the file under ``root`` when given)."""
    from engine.relay.schema import ensure
    from engine.store import Store
    store = Store.open(Path(root) / "engine.sqlite3") if root is not None else Store.open()
    ensure(store)
    return store


def stamp_migrated(store, *, stamp: float = STAMP) -> None:
    """Mark the relay cutover applied in this isolated store (the one admitted migration stamp)."""
    from engine.relay.migrate import _apply
    _apply(store, [], stamp=stamp)


def stamp_bookkeeping(store, *, at: float = STAMP) -> None:
    """Admit an isolated standard program for real typed launch-sensitivity reads."""
    from engine.prog.bookkeeping import Bookkeeping
    from engine.prog import ProgRecords
    from engine.meta import index, records
    ProgRecords.ensure(store)
    programs = ProgRecords(store)
    programs.mark_migrated(at=at)
    programs.mark_engine_typed_migrated(at=at)
    index.ensure(store)
    records.ensure(store)
    with store.write("meta") as tx:
        records.put_program_truth(tx, {"handle": PROGRAM, "kind": "full",
                                       "sensitivity_class": "standard", "updated_at": at})
    Bookkeeping.ensure(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', ?)",
                   (str(float(at)),))


def delete_series(store, series: str) -> None:
    """Delete one series and every typed child row; the migration stamp and other series stay."""
    from engine.relay.schema import canon_ap
    canonical = canon_ap(series)
    with store.write("relay") as tx:
        for table in _CHILD_TABLES:
            tx.execute(f"DELETE FROM {table} WHERE series_ap = ?", (canonical,))
        tx.execute("DELETE FROM relay_series WHERE series_ap = ?", (canonical,))


def _record_list(records) -> list[dict]:
    if isinstance(records, dict):
        return [copy.deepcopy(records)]
    return [copy.deepcopy(record) for record in records]


def _fixture_record(record: dict, series: str, stamp: float) -> dict:
    """The production-shaped fixture state in the importer's record dialect.

    ``R.validate_start`` returns ``standing_lines`` as the live ``{S1: {...}}`` mapping and the old fixtures use the
    literal ``"fixture"`` where an attempt has no clock; the importer reads a standing-line list and a real epoch.
    """
    record = copy.deepcopy(record)
    record.setdefault("series", series)
    lines = record.get("standing_lines")
    if isinstance(lines, dict):
        record["standing_lines"] = [
            {"line_id": line_id, "ordinal": int(line_id[1:]) if line_id[1:].isdigit() else index,
             "binding": bool(value.get("binding")), "text": value.get("text", "")}
            for index, (line_id, value) in enumerate(sorted(lines.items()), 1)]
    for leg in record.get("legs") or []:
        first = leg.get("first_input")
        if first:
            first["answer"] = R.encode_first_input_answer(first.get("answer"))
        for attempt in leg.get("attempts") or []:
            if attempt.get("start") == "fixture":
                attempt["start"] = stamp
            if attempt.get("end") == "fixture":
                attempt["end"] = stamp
    for role in ("finder", "adjudicator"):
        first = ((record.get("audit_progress") or {}).get(role) or {}).get("first_input")
        if first:
            first["answer"] = R.encode_first_input_answer(first.get("answer"))
    return record


def seed_records(store, *records, stamp: float = STAMP) -> list[str]:
    """Import one or more legacy-shaped records as typed rows; each named series is replaced first."""
    from engine.relay.migrate import _apply, _existing_series, _order_plans, _plan_series, _validate_plan
    if len(records) == 1 and isinstance(records[0], (list, tuple)):
        records = tuple(records[0])
    plans = [_plan_series(record, stamp) for record in _record_list(records)]
    known = {plan["series"]["series_ap"] for plan in plans}
    needed = {plan["series"]["lump_with_ap"] for plan in plans if plan["series"]["lump_with_ap"]}
    existing = _existing_series(store, needed)
    ordered = _order_plans(plans, known | set(existing), existing)
    _validate_plan(ordered, existing, known)
    # Delete children before parents so a replaced lump child never blocks its parent's delete.
    for plan in reversed(ordered):
        delete_series(store, plan["series"]["series_ap"])
    _apply(store, ordered, stamp=stamp)
    return [plan["series"]["series_ap"] for plan in ordered]


def read_view(store, series: str = SERIES) -> dict:
    """The one transient working view production projects from the typed rows (``RelayRun.read``)."""
    return R.read_series(series, store=store)


def legacy_record(view: dict) -> dict:
    """Project a live read view back into the importer's legacy record shape.

    This is only for tests that need to re-seed a series after a *synthetic* edit of the projected view (the report
    fixtures add a hand-built historical leg).  Production never round-trips its own view; live changes go through
    named ``RelayStore`` transitions.
    """
    record = {key: copy.deepcopy(value) for key, value in view.items()
              if key not in ("_piece_rows", "revision", "owner_alive", "lumped_records", "test_runs")}
    record["version"] = view.get("revision")
    standing = view.get("standing_lines")
    if isinstance(standing, dict):
        record["standing_lines"] = [
            {"line_id": line_id, "ordinal": int(line_id[1:]) if line_id[1:].isdigit() else index,
             "binding": bool(value.get("binding")), "text": value.get("text", "")}
            for index, (line_id, value) in enumerate(sorted(standing.items()), 1)]
    run = record.get("prescreen_run")
    if isinstance(run, dict):
        # The typed column holds the whole projected run; the importer reads its ``summary`` key and separate
        # open/base/head columns, so keep the run whole as the summary it stores back.
        record["prescreen_run"] = {**copy.deepcopy(run), "summary": copy.deepcopy(run)}
    legs = []
    for leg in record.get("legs") or []:
        item = copy.deepcopy(leg)
        if item.get("handup") and "addendum" not in item:
            item["addendum"] = copy.deepcopy(item["handup"])
        legs.append(item)
    record["legs"] = legs
    return record


class RelayFixture:
    """A real ``RelayRun`` plus the test-only seeding surface production never exposes."""

    def __init__(self, series: str = SERIES, *, root=None):
        from engine.relay.store import RelayStore
        self.series = f"[ap:{R.series_core(series)}]"
        self._store = open_store(root)
        self.run = R.RelayRun(self.series, store=self._store)
        self.writer = RelayStore(self._store)
        self.store = self._store

    # ------------------------------------------------------------------ production view
    @property
    def program(self) -> str:
        return PROGRAM

    def read(self) -> dict:
        return self.run.read()

    def exists(self) -> bool:
        from engine.relay.store import RelayStore
        return RelayStore.get_series(self.store, self.series) is not None

    def snapshot(self) -> dict:
        """The exact typed graph: the deterministic comparison for 'nothing was written' assertions."""
        from engine.relay.store import RelayStore
        return RelayStore.load_series_snapshot(self.store, self.series)

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ seeding
    def seed(self, *records, stamp: float = STAMP):
        """Replace this fixture's series with typed rows imported from legacy-shaped record(s)."""
        normalized = [_fixture_record(record, self.series, stamp) for record in _record_list(records or ())]
        seed_records(self.store, normalized, stamp=stamp)
        return self

    def seed_view(self, view: dict | None = None, *, stamp: float = STAMP):
        """Re-seed from a projected view (the legacy shape the importer normalized before)."""
        seed_records(self.store, legacy_record(view or self.read()), stamp=stamp)
        return self

    def reset(self) -> None:
        """Remove this series and its rows, as a fresh folder would leave it; the stamp stays applied."""
        delete_series(self.store, self.series)
        return self

    # ------------------------------------------------------------------ named typed setup writes
    def set_ruling(self, ruling: str) -> None:
        self.writer.update_series(self.series, ruling_ap=ruling)

    def set_cancel(self, value: bool = True) -> None:
        if value:
            self.writer.request_cancel(self.series)
        else:
            with self.store.write("relay") as tx:
                tx.execute("UPDATE relay_series SET cancel_requested = 0 WHERE series_ap = ?", (self.series,))

    def release_owner(self) -> None:
        """The dead-owner fixture: clear the full recorded witness without touching any other fact."""
        self.writer.release_owner(self.series)

    def _series_sql(self, **values) -> None:
        """A typed series-column write the store's named methods do not expose (fixture setup only)."""
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self.store.write("relay") as tx:
            tx.execute(f"UPDATE relay_series SET {assignments} WHERE series_ap = ?",
                       (*values.values(), self.series))

    def set_worktree(self, path) -> None:
        self._series_sql(worktree_path=str(path))

    def set_base(self, sha) -> None:
        self._series_sql(base_sha=sha)

    def set_record_format(self, value: int) -> None:
        self._series_sql(record_format=int(value))

    def set_audit(self, *, verdict=None, confidence=None, socket=None, work_order_items=None,
                  covered_by=None) -> None:
        values = {}
        if verdict is not None:
            values["audit_status"] = verdict
        if confidence is not None:
            values["audit_confidence"] = confidence
        if socket is not None:
            values["audit_verdict_socket_ap"] = socket
        if work_order_items is not None:
            values["audit_work_order_count"] = work_order_items
        if covered_by is not None:
            values["audit_covered_by_series_ap"] = covered_by[0]
            values["audit_covered_by_report_ap"] = covered_by[1]
        self.writer.update_series_audit(self.series, **values)

    def set_interim_return(self, reason: str = "audit_running", report=None, consumed: bool = False) -> None:
        self.writer.set_interim_return(self.series, reason=reason, report_ap=report, consumed=consumed)

    def clear_interim_return(self) -> None:
        self._series_sql(interim_outcome_reason=None, interim_report_ap=None, interim_consumed=0)

    def set_deferred_audit(self, report, superseded_by=None) -> None:
        self.writer.update_series_audit(self.series, audit_deferred_flag=True, audit_deferred_report_ap=report,
                                        audit_superseded_by_ap=superseded_by)

    def append_order(self, kind: str, *, piece=None, ruling=None, check=None, reason=None) -> None:
        self.writer.append_series_order(self.series, order_kind=kind, piece_id=piece, ruling_ap=ruling,
                                        check_ap=check, reason=reason)

    def record_acceptance(self, *, kind: str, paths, before=None, after=None, head=None, ruling_ap=None,
                          after_landing=None) -> None:
        leg_num, evaluation_num = after_landing if after_landing else (None, None)
        self.writer.record_acceptance(self.series, kind=kind, paths=paths, before=before, after=after,
                                      head_sha=head, ruling_ap=ruling_ap, after_leg_num=leg_num,
                                      after_evaluation_num=evaluation_num)

    def hand_up(self, piece: str, reason: str = "", *, ruling=None) -> None:
        self.writer.update_piece(self.series, piece, state="handed_up", step_up_pending=True,
                                 step_up_reason=reason)
        if ruling:
            self.append_order("hand_up", piece=piece, ruling=ruling, reason=reason)

    def seed_unstarted_step_up(self, *, leg_num: int, socket: str, header: dict, reason: str = "") -> None:
        """A synthetically popped step-up leg, in the real typed shape the report reads."""
        from engine.relay.migrate import _unstarted_leg
        row = _unstarted_leg(1, "step_up_deferred",
                             {"leg": leg_num, "socket": socket, "header": header, "attempts": [],
                              "start_error": reason or None}, fallback=STAMP)
        with self.store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_unstarted_legs(series_ap, seq, leg_num, disposition, role, socket_ap, "
                "header_json, agent_list_json, attempts_json, start_error, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (self.series, row["seq"], row["leg_num"], row["disposition"], row["role"], row["socket_ap"],
                 row["header_json"], row["agent_list_json"], row["attempts_json"], row["start_error"],
                 row["recorded_at"]))

    def arm_piece_check(self, ruling: str) -> None:
        """The standing delegation the owner reads from the typed series columns."""
        self._series_sql(piece_check_armed=1, piece_check_ruling_ap=ruling)

    def seed_piece_check(self, record: dict) -> None:
        """A retained delegated piece-check row, in its typed columns (the U2 report fixtures)."""
        self.writer.open_piece_check(
            self.series, check_id=record["id"], piece_id=record["piece"], leg_num=record["leg"],
            phase=record.get("phase", "applied"), socket_ap=record.get("socket"), session_id=record.get("session"),
            evaluation_num=record.get("evaluation"), check_num=record.get("number", 1), kind=record.get("kind", "build"))
        self.writer.submit_piece_check(self.series, record["id"], verdict=record["verdict"]["verdict"],
                                       phase=record.get("phase", "applied"),
                                       verdict_reason=record["verdict"].get("reason"))
        self.writer.update_piece_check(
            self.series, record["id"], attempts=record.get("attempts", ()),
            application_ap=record.get("application"), action=record.get("action"))

    def complete_evaluation(self, leg_num: int, number: int) -> None:
        """Mark a directly appended evaluation completed, as the owner's credit step does."""
        self.writer.upsert_evaluation(self.series, leg_num, number, status="completed")

    def set_evaluation_result(self, leg_num: int, number: int, *, action=None, reason=None, detail=None,
                              complete=None, causes=None, flags=None) -> None:
        """Replace one completed evaluation's result columns (the compact report's held-cause fixtures)."""
        values = {"result_action": action, "result_reason": reason, "result_detail": detail,
                  "result_complete": None if complete is None else int(bool(complete))}
        if causes is not None:
            values["result_causes"] = causes
        if flags is not None:
            values["result_flags"] = flags
        self.writer.upsert_evaluation(self.series, leg_num, number, **values)


# ---------------------------------------------------------------------- the worker's landing


def handup_refs(value: dict) -> list[dict]:
    """One fixture addendum's declarations as the writer's typed refs, line- and piece-shaped as the CLI's are."""
    refs: list[dict] = []
    for entry in value.get("stale") or []:
        identifier, separator, detail = str(entry).partition(":")
        refs.append({"ref_kind": "stale_line",
                     "line_id": identifier.strip() if separator and identifier.strip() else None,
                     "detail": detail.strip() if separator and detail.strip() else str(entry)})
    for entry in value.get("departures") or []:
        identifier, separator, detail = str(entry).partition(":")
        refs.append({"ref_kind": "departure",
                     "piece_id": identifier.strip() if separator and identifier.strip() else None,
                     "detail": detail.strip() if separator and detail.strip() else str(entry)})
    for entry in value.get("done_when_unsure") or []:
        # Stored whole: the schema has no item column, and the view rebuilds `id: detail` from line/piece ids only.
        refs.append({"ref_kind": "done_when_unsure", "detail": str(entry)})
    for entry in value.get("new_facts") or []:
        refs.append({"ref_kind": "new_fact", "detail": str(entry)})
    for entry in value.get("dead_ends") or []:
        refs.append({"ref_kind": "dead_end", "detail": str(entry)})
    return refs


def submit_handup(series, leg_num: int, value: dict, head, *, attempt: int | None = None,
                  base=None, leg_status: str = "held"):
    """Submit one fixture worker landing through ``RelayStore.record_handup`` (never through a note parser).

    ``series`` may be a ``RelayFixture`` or a ``RelayRun``; a plain handle opens its own run.  ``value`` is the
    legacy-shaped addendum dict every old fixture already builds; its landing, confidence, flag, pieces, open
    piece, next step, authored doubts, stronger-seat request, flag detail and declarations become typed rows.
    """
    runner = series if isinstance(series, RelayFixture) else None
    run = runner.run if runner is not None else (series if isinstance(series, R.RelayRun) else R.RelayRun(series))
    view = run.read()
    leg = next((row for row in view["legs"] if row["leg"] == leg_num), None)
    if leg is None:
        raise AssertionError(f"fixture hand-up for a leg that does not exist: {leg_num}")
    return run.writer.record_handup(
        run.series, leg_num, attempt=attempt, landing=value["landing"], confidence=value["confidence"],
        flag=value.get("flag") or "none", head_sha=head,
        base_sha=base if base is not None else (leg.get("base_sha") or view.get("base")),
        leg_status=leg_status, pieces_done=value.get("pieces_done") or (),
        piece_open=value.get("piece_open") or None, next_step=value.get("next_step") or None,
        step_up=value.get("step_up"), doubts=value.get("doubts", ""), flag_detail=value.get("flag_detail", ""),
        refs=handup_refs(value))


@pytest.fixture
def relay_engine(tmp_path, monkeypatch):
    """A private migrated engine store path plus the environment every RelayRun in the test resolves."""
    return engine_root(tmp_path, monkeypatch)
