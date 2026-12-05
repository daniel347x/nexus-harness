"""The locked record vocabulary and its one historical classifier."""
from pathlib import Path
import tomllib


LIST = Path(__file__).resolve().parents[1] / "config/record_kinds.toml"


def test_record_and_docket_words_are_disjoint():
    data = tomllib.loads(LIST.read_text(encoding="utf-8"))
    assert not set(data["records"]) & set(data["entries"])
    assert set(data["entries"]) == {"question", "notice", "act", "wait"}
    assert "qa" in data["records"] and "question" not in data["records"]


def test_design_has_nineteen_program_kinds_in_seven_families():
    data = tomllib.loads(LIST.read_text(encoding="utf-8"))
    records = data["records"]
    assert data["list_version"] == 1
    assert set(records) == {
        "program", "skyview", "spec", "brief", "card", "conductor_state", "ledger",
        "scope", "socket", "decision", "consolidation", "audit", "verdict",
        "report", "human", "steer", "qa", "log", "note", "page", "unknown",
    }
    program = {key: value for key, value in records.items() if key not in ("page", "unknown")}
    assert len(program) == 19
    assert {value["family"] for value in program.values()} == {
        "program", "plan", "state", "work", "account", "message", "support",
    }
    for value in (*records.values(), *data["entries"].values()):
        assert value["test"] and "\n" not in value["test"]
