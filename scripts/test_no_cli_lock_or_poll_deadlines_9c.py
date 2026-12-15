"""Unit 9 9c mechanical & behavioral tests: zero unapproved CLI/utility deadlines, caches, swallows, or --headless=false."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import subprocess

import pytest

SCRIPTS = Path(__file__).resolve().parent


def test_headless_chrome_refuses_non_headless_flag_and_has_no_timeout_or_sleep_loop():
    script = SCRIPTS / "headless_chrome.sh"
    src = script.read_text(encoding="utf-8")
    assert "OC_CHROME_TIMEOUT" not in src
    assert "timeout --kill-after" not in src
    assert "sleep 0.1" not in src
    done = subprocess.run(
        ["bash", str(script), "--headless=false", "about:blank"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2
    assert "refusing --headless=false" in done.stderr


def test_oc_workflowy_tab_has_no_deadline_or_poll_loop(monkeypatch):
    import oc_workflowy_tab as tab

    assert not hasattr(tab, "TabClient")
    src = Path(tab.__file__).read_text(encoding="utf-8")
    assert "settimeout" not in src
    assert "asyncio.sleep" not in src
    assert "wait_seconds" not in src

    profile = tab.Profile(root=Path("/tmp"), directory="Profile 1", name="Dan", email="dan@example.com")
    statuses = [
        {"endpoints": [], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 0}]},
        {"endpoints": [], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 0}]},
        {"endpoints": [{"connection_id": "c1"}], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 1}]},
    ]
    opened: list[tuple[str, str]] = []

    async def fake_status(_wf):
        return statuses.pop(0)

    monkeypatch.setattr(tab, "broker_status", fake_status)
    monkeypatch.setattr(tab, "chrome_roots", lambda: [])
    monkeypatch.setattr(tab, "resolve_profile", lambda _roots: profile)
    monkeypatch.setattr(tab, "open_tab", lambda prof, url: opened.append((prof.directory, url)))

    out = asyncio.run(tab.recover(object()))
    assert opened == [("Profile 1", tab.WORKFLOWY_URL)]
    assert "broker endpoint registered" in out


def test_nexus_vocab_reads_without_mtime_cache(tmp_path):
    import nexus_vocab as nv

    src = Path(nv.__file__).read_text(encoding="utf-8")
    assert "st_mtime" not in src
    assert "_cache" not in src

    cfg = tmp_path / "vocab.toml"
    cfg.write_text(
        'schema_version = 1\nsource = "test"\n[dock]\nanchor_dock_tags = ["#wfy-ns"]\n'
        'local_dock_postfixes = ["local"]\nfavorite_dock_postfixes = ["fav"]\ndeprecated_dock_postfixes = ["deprecated"]\n',
        encoding="utf-8",
    )
    v1 = nv.load_dock_vocabulary(path=cfg)
    assert v1.bases == ("wfy-ns",)
    cfg.write_text(
        'schema_version = 1\nsource = "test"\n[dock]\nanchor_dock_tags = ["#wfy-ns", "#wfy-alt"]\n'
        'local_dock_postfixes = ["local"]\nfavorite_dock_postfixes = ["fav"]\ndeprecated_dock_postfixes = ["deprecated"]\n',
        encoding="utf-8",
    )
    v2 = nv.load_dock_vocabulary(path=cfg)
    assert v2.bases == ("wfy-ns", "wfy-alt")


def test_oc_measure_drops_cache_and_proxy_ttl_and_surfaces_malformed_json():
    import oc_measure as m

    assert not hasattr(m, "CACHE_PATH")
    assert not hasattr(m, "CACHE_TTL_S")
    assert not hasattr(m, "PROXY_TTL")
    with pytest.raises(ValueError, match="malformed render_symbols JSON"):
        m.map_roots([("render", "lightning_rod render_symbols {not-json")])
    with pytest.raises(ValueError, match="malformed render_symbols JSON"):
        m.mapped_symbols([("render", "lightning_rod render_symbols {not-json")])


def test_oc_shelves_imports_cleanly_without_oc_common_and_fixes_beacon():
    import oc_shelves as sh

    assert len(sh.SHELVES) >= 1
    assert sh.clean_name("[name: not editable] Hello") == "Hello"
    src = Path(sh.__file__).read_text(encoding="utf-8")
    assert "\n# @beacon[\n#   id=oc_shelves@main," in src


def test_c3a_utilities_have_no_unapproved_timeouts_or_sleeps():
    checked = [
        "workflowy_endpoint.py",
        "oc_vitals.py",
        "oc_measure.py",
        "oc_pocock.py",
        "oc_workflowy_tab.py",
        "oc_qrun.py",
        "oc_shelves.py",
        "oc_stream_status.py",
        "oc_feature_smoke.py",
        "nexus_vocab.py",
        "oc_export_relocate.py",
    ]
    forbidden = re.compile(r"timeout\s*=|time\.sleep|asyncio\.sleep|settimeout\(|run_bounded|contextlib\.suppress\(Exception\)")
    for name in checked:
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        hits = [f"{name}:{i}: {line}" for i, line in enumerate(src.splitlines(), 1) if forbidden.search(line)]
        assert hits == [], f"Unexpected timeout/sleep/suppress hits: {hits}"
