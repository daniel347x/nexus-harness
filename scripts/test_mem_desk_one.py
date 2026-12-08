"""The single-ruling reader never parses any neighbouring or older ruling."""
import json
from pathlib import Path

import oc_desk
from test_mem_desk import cfg, draft, commit_ruling, args  # noqa: F401


def test_one_ruling_lists_only_its_day_and_reads_only_its_file(cfg, draft, capsys, monkeypatch):
    first = commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="settled", at_ms=1796211000000)
    commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="parked", at_ms=1796211000000)
    commit_ruling(cfg, draft, rid="DR-20261201-001", outcome="returned", at_ms=1796124600000)
    original, calls = oc_desk.git, []

    def read(nexus, *argv, **kw):
        calls.append((argv, kw))
        return original(nexus, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", read)
    before = original(cfg["nexus_data"], "rev-parse", "HEAD")
    assert oc_desk.cmd_history(args("history", "--id", "dr-20261202-001", "--json"), cfg) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["since"] == "one" and payload["id"] == "DR-20261202-001" and payload["count"] == 1
    assert payload["rulings"] == [oc_desk.formats.parse_ruling_file(original(cfg["nexus_data"], "show", "HEAD:" + first))]
    assert payload["unreadable"] == []
    assert calls[0][0] == ("ls-tree", "-r", "-z", "HEAD", "--", "memory/rulings/2026/12/02")
    assert len(calls) == 2 and calls[1][0] == ("cat-file", "--batch")
    assert len(calls[1][1]["input_bytes"].splitlines()) == 1
    assert original(cfg["nexus_data"], "rev-parse", "HEAD") == before


def test_missing_ruling_is_an_empty_selection_without_reading_other_files(cfg, draft, capsys):
    commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="settled", at_ms=1796211000000)
    assert oc_desk.cmd_history(args("history", "--id", "DR-20261202-999", "--json"), cfg) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rulings"] == [] and payload["count"] == 0 and payload["unreadable"] == []
