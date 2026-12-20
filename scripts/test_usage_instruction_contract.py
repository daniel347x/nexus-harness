"""Source-data checks for current quota sampling, posture and pace teaching."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_reference_sampling_names_the_normalized_snapshot_and_import_choice():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    sample = section.split("`usage_db sample`", 1)[1].split("`oc.sh posture`", 1)[0]
    assert "`oc.sh subscriptions snapshot`" in sample
    assert "`--import-file PATH`" in sample
    assert "ledger account" not in sample


def test_reference_posture_distinguishes_live_readings_from_derived_bands():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    posture = section.split("`oc.sh posture`", 1)[1].split("`usage_db query", 1)[0]
    assert "direct provider meter readings" in posture
    assert "Room" in posture
    assert "six-hour" in posture
    assert "does not compute family bands" in posture
    assert "older than 15 minutes" not in posture
    assert "helper starts rank unknown" not in posture


def test_reference_pace_names_latest_stored_readings_and_optional_target():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    pace = section.split("`usage_db pace", 1)[1].split("`usage_db timers", 1)[0]
    assert "latest stored reading" in pace
    assert "`used_percent`" in pace
    assert "`resets_at`" in pace
    assert "100 percent" in pace
    assert "not known" in pace
    assert "own-calls estimate" not in pace
    assert "burn (1/6/24 h" not in pace


def test_pool_diagram_filter_names_actual_closures_not_a_cash_route_rule():
    text = (ROOT / "docs/architecture/opc-pool-choice.md").read_text()
    candidate_filter = text.split('FILT["', 1)[1].split('"]', 1)[0]
    assert "Room.allocator(program).closed_families" in candidate_filter
    assert "OpenRouter retains its declared pool identity" in candidate_filter
    assert "cash_route_closed at C7" not in candidate_filter
