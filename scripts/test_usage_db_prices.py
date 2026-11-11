"""Usage-database prices: OpenCode Go's DeepSeek list price, doubled in DeepSeek's peak hours by call time."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_prices as prices  # noqa: E402
import usage_db_store  # noqa: E402

MON_PEAK = datetime(2026, 11, 16, 7, 30, tzinfo=timezone.utc).timestamp()      # Monday 07:30 UTC: peak
MON_OFF = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc).timestamp()       # Monday noon UTC: off-peak
SAT_PEAK_HOUR = datetime(2026, 11, 14, 7, 30, tzinfo=timezone.utc).timestamp()  # Saturday: off-peak all day


@pytest.mark.parametrize("stamp,peak", [(MON_PEAK, True), (MON_OFF, False), (SAT_PEAK_HOUR, False),
                                        (datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc).timestamp(), True),
                                        (datetime(2026, 11, 17, 4, 0, tzinfo=timezone.utc).timestamp(), False),
                                        (datetime(2026, 11, 17, 9, 59, tzinfo=timezone.utc).timestamp(), True)])
def test_go_peak_schedule(stamp, peak):
    assert prices.is_go_peak(stamp) is peak


def test_go_deepseek_is_priced_at_list_and_doubled_at_peak(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    for index, stamp in enumerate((MON_PEAK, MON_OFF)):
        db.execute("INSERT INTO calls (id, session_id, timestamp, provider, model, usage_known, input_uncached, "
                   "cache_read, output) VALUES (?, 's', ?, 'opencode-go', 'deepseek-v4.1-flash', 1, ?, ?, ?)",
                   (f"c{index}", stamp, 1_000_000, 100_000_000, 1_000_000))
    prices.seed_prices(db, catalog=tmp_path / "no-catalog.json")      # the LIST_PRICES row alone prices it
    prices.price_calls(db)
    usd = dict(db.execute("SELECT id, api_proxy_usd FROM calls").fetchall())
    assert usd["c1"] == pytest.approx(0.15 + 0.3 + 0.6)                  # off-peak list price
    assert usd["c0"] == pytest.approx(2 * usd["c1"])


def test_fable_52_is_priced_at_its_own_list_price_never_as_fable_5(tmp_path):
    catalog = tmp_path / "models.json"                                     # the catalog knows 5 and 5.1, not 5.2
    catalog.write_text('{"anthropic": {"models": {'
                       '"claude-fable-5": {"cost": {"input": 10, "output": 50, "cache_read": 1, "cache_write": 12.5}},'
                       '"claude-fable-5-1": {"cost": {"input": 10, "output": 50, "cache_read": 0.25, "cache_write": 12.5}}}}}',
                       encoding="utf-8")
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    for index, model in enumerate(("claude-fable-5-2", "claude-fable-5-1")):
        db.execute("INSERT INTO calls (id, session_id, timestamp, provider, model, usage_known, input_uncached, "
                   "cache_read, output) VALUES (?, 's', ?, 'anthropic', ?, 1, ?, ?, ?)",
                   (f"c{index}", MON_OFF, model, 1_000_000, 10_000_000, 1_000_000))
    prices.seed_prices(db, catalog=catalog)
    prices.price_calls(db)
    usd = dict(db.execute("SELECT id, api_proxy_usd FROM calls").fetchall())
    assert usd["c0"] == pytest.approx(8 + 10 * 0.2 + 40)                  # Fable 5.2: $8 / $0.20 / $40 per M
    assert usd["c1"] == pytest.approx(10 + 10 * 0.25 + 50)                # Fable 5.1 unchanged, from the catalog
