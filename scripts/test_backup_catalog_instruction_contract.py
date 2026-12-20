"""Source-data checks for backup catalog teaching; no backup or host operation is imported."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_host_backup_title_names_restart_records_without_changing_declared_scope():
    config = json.loads((ROOT / "config/backup.json").read_text(encoding="utf-8"))
    group = config["groups"]["F"]
    assert group["title"] == "Claude host restart records"
    assert group["kind"] == "sqlite"
    assert group["source"] == ".local/state/opencode-companion/claude-headless/host.sqlite3"
    assert group["tiers"] == ["6h"]
    assert group["retention_domain"] == "host"
    assert group["library"] == {"weekly": "host", "only_when_clean": True}
    assert group["restore"]["start"].endswith("/scripts/claude_host.sh start")


def test_backup_diagram_points_to_the_watchdogs_receipt_health_file():
    diagram = (ROOT / "docs/architecture/opc-backup.md").read_text(encoding="utf-8")
    assert r"reads E:\\WSL-Backup\\receipts\\health.json" in diagram
    assert r"root/health.json" not in diagram
