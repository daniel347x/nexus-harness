"""Targeted Destination 2 tests for scripts/oc_fork_packet.py (U9-P1, U9-P12, U9-P13, [ap:EMOIVB]).

Runs strictly on tmp_path; touches zero live stores, hosts, sockets, or Workflowy daemons.
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
import time

import pytest

import oc_fork_packet as fp


def _sample_packet(text: str = "hello fork") -> fp.Packet:
    return fp.Packet(
        text=text,
        summary={
            "kind": "always",
            "bytes": len(text.encode("utf-8")),
            "est_tokens": len(text.encode("utf-8")) // 4,
            "wall_ms": 5,
            "items": [
                {
                    "name": "Quick worker rules",
                    "group": "always",
                    "source": str(fp.quick_rules_path()),
                    "status": "ok",
                    "ms": 2,
                    "bytes": len(text.encode("utf-8")),
                }
            ],
        },
        _hashes=("a" * 64,),
        parts={"always": text},
    )


def test_quick_rules_uses_latest_published_root():
    p = fp.quick_rules_path()
    assert p.name == "quick_worker_doctrine.md"
    assert p.parts[-3:] == ("agents", "prompts", "quick_worker_doctrine.md")
    assert p.is_file()
    names = [r.name for r in fp.READS]
    assert "Codebook" not in names
    posture_read = next(r for r in fp.READS if r.name == "Posture")
    assert posture_read.target == ("posture",)
    assert not hasattr(posture_read, "fallback")


def test_no_wait_deadline():
    src = Path(fp.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "FORK_PACKET_WAIT_S",
        "CACHE_SECONDS",
        "SAVED_POLL_S",
        "run_bounded",
        "ObservationBudget",
        "_DaemonExecutor",
        "wait_saved",
        "st_mtime",
        "timeout=",
    ):
        assert forbidden not in src, f"unexpected forbidden token in oc_fork_packet.py: {forbidden}"
    sig = inspect.signature(fp.gather)
    assert "deadline_s" not in sig.parameters
    assert not hasattr(fp, "begin")
    assert not hasattr(fp, "save_when_ready")
    assert not hasattr(fp, "wait_saved")


def test_prune_by_recorded_created_at_lists_unrecorded(tmp_path, monkeypatch):
    monkeypatch.setattr(fp, "PACKET_DIR", tmp_path)
    monkeypatch.setattr(fp, "KEEP_PACKETS", 2)

    # Create three receipts with explicit recorded created_at timestamps and one without created_at.
    p = _sample_packet("body")
    r_old = p.save("fork-old", created_at="2026-12-10T01:00:00Z")
    r_mid = p.save("fork-mid", created_at="2026-12-11T01:00:00Z")
    assert r_old["removed"] == []
    assert r_mid["removed"] == []

    # Write a legacy receipt without created_at — prune MUST list it and NEVER delete it.
    unrec = tmp_path / "fork-legacy.json"
    unrec.write_text(json.dumps({"fork": "fork-legacy", "files": {}}), encoding="utf-8")

    # Touch fork-old so its filesystem mtime is NEWEST, proving prune uses created_at and NOT mtime.
    future = time.time() + 3600
    (tmp_path / "fork-old.json").touch()
    import os

    os.utime(tmp_path / "fork-old.json", (future, future))

    r_new = p.save("fork-new", created_at="2026-12-12T01:00:00Z")
    assert r_new["removed"] == ["fork-old.json"]
    assert r_new["unrecorded"] == ["fork-legacy.json"]
    assert not (tmp_path / "fork-old.json").exists()
    assert not (tmp_path / "fork-old.always.md").exists()
    assert (tmp_path / "fork-mid.json").exists()
    assert (tmp_path / "fork-new.json").exists()
    assert unrec.exists()

    saved_new = fp.read_saved("fork-new")
    assert saved_new is not None
    assert saved_new["created_at"] == "2026-12-12T01:00:00Z"


def test_save_failure_named(tmp_path, monkeypatch):
    monkeypatch.setattr(fp, "PACKET_DIR", tmp_path)
    p = _sample_packet("body")

    with pytest.raises(ValueError, match="invalid fork_id"):
        p.save("../escape")

    # Corrupt existing receipt causes prune to fail visibly by name (zero silent swallow).
    (tmp_path / "corrupt.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(fp.ForkPacketSaveError, match="fork_packet_prune_unreadable"):
        p.save("fork-good")


def test_gather_synchronous_without_cache_or_swallow(tmp_path, monkeypatch):
    doc = tmp_path / "doctrine.md"
    doc.write_text("Rule 1: first-class state only.\n", encoding="utf-8")
    monkeypatch.setattr(fp, "quick_rules_path", lambda: doc)
    monkeypatch.setattr(fp, "QUICK_RULES", str(doc))
    monkeypatch.setattr(
        fp,
        "READS",
        (
            fp.Read("Quick worker rules", "file", str(doc), None, "always", 40_000),
            fp.Read(fp.LAUNCH_DOCTRINE, "text", fp.LAUNCH_DOCTRINE, None, "launch", 24_000),
        ),
    )

    pkt = fp.gather(("always", "launch"), texts={fp.LAUNCH_DOCTRINE: "Launch text"})
    assert "Rule 1: first-class state only." in pkt.parts["always"]
    assert "Launch text" in pkt.parts["launch"]
    assert pkt.summary["kind"] == "always+launch"

    with pytest.raises(ValueError, match="unknown packet group"):
        fp.gather(("nonexistent",))
