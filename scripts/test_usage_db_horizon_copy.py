"""Opt-in acceptance on the worker's SQLite backup, never on the live ledger."""
import hashlib
import faulthandler
import json
import os
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


def test_dry_run_and_fixed_demand_on_the_read_only_backup(monkeypatch):
    path = os.environ.get("S4_LEDGER_COPY")
    if not path:
        pytest.skip("The private ledger copy was not requested")
    path = Path(path).resolve()
    assert path == Path("/tmp/opencode/2250HK/s4/usage-copy.sqlite")
    import usage_db_horizon as horizon
    from usage_db_store import connect, state_get
    from allocator_telemetry import derive_demand_language
    from types import SimpleNamespace
    import oc_view_usage
    import usage_db_lines
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "transcription-pane"))
    import pane_tokens
    monkeypatch.setattr(horizon, "_app_has_readers", lambda: True)
    db = connect(path)
    try:
        db.commit()
        faulthandler.dump_traceback_later(90, repeat=False)
        print("COPY CHECKPOINT schema ready", flush=True)
        lib = SimpleNamespace(usage=oc_view_usage, lines=usage_db_lines)
        life_before = pane_tokens.Directory(db, lib, 0).life(db)
        print("COPY CHECKPOINT lifetime totals read", flush=True)
        before = derive_demand_language(db)
        print("COPY CHECKPOINT fixed demand derived", flush=True)
        before_bytes = json.dumps(before, sort_keys=True, separators=(",", ":")).encode()
        changes = db.total_changes
        now = time.time()
        plan = horizon.fold(db, now=now)
        assert changes == db.total_changes
        print("COPY DRY RUN " + json.dumps(plan, sort_keys=True), flush=True)
        result = horizon.fold(db, now=now, apply=True)
        assert result["folded_rows"] == sum(plan["would_fold"].values())
        after = derive_demand_language(db)
        assert after == before
        life_after = pane_tokens.Directory(db, lib, 0).life(db)
        difference = {key: {"before": life_before.get(key), "after": life_after.get(key)}
                      for key in set(life_before) | set(life_after) if life_before.get(key) != life_after.get(key)}
        assert not difference, json.dumps(difference, sort_keys=True)
        assert state_get(db, "allocator:demand_derivation") == before
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        page = db.execute("PRAGMA page_size").fetchone()[0]
        live = (db.execute("PRAGMA page_count").fetchone()[0] -
                db.execute("PRAGMA freelist_count").fetchone()[0]) * page
        print("COPY APPLIED " + json.dumps({
            "result": result, "fixed_demand_sha256": hashlib.sha256(before_bytes).hexdigest(),
            "fixed_demand_bytes": len(before_bytes), "copy_live_bytes_after": live,
            "copy_file_bytes_after": path.stat().st_size,
        }, sort_keys=True), flush=True)
    finally:
        faulthandler.cancel_dump_traceback_later()
        db.close()
