"""Real-owner failing-first Phase A tests for [ap:X7XMQ5] rev 3 (Gates G1a & G4a only).

Covers strictly Phase A carrier staging, repository prompt/overlay alignment, and
additive schema-only Step 11 (sessions.stop_note) with zero launcher directory
switches, zero stop_note production queries/readers/writers, zero live state touches,
and zero HOME assignment.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_catalog  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
import engine.store as engine_store  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_permission_preflight  # noqa: E402
import oc_seat  # noqa: E402
import opencode_server as s  # noqa: E402
import prompt_composer  # noqa: E402


def _fixture_agent(name: str, body: str = "fixture body") -> bytes:
    return (
        agent_catalog.MANAGED_AGENT_HEADER
        + f"description: '{name} fixture'\nmode: subagent\n---\n{body}\n"
    ).encode("utf-8")


def _stage_install_world(tmp_path: Path) -> tuple[Path, Path, Path, dict[Path, bytes]]:
    """Build private literal temp repo/config/home directories with sentinel files."""
    repo = tmp_path / "repo"
    cfg_home = tmp_path / "cfg"
    user_home = tmp_path / "home"
    (repo / "config").mkdir(parents=True)
    (repo / "plugins").mkdir(parents=True)
    (cfg_home / "agents").mkdir(parents=True)
    (cfg_home / "plugins").mkdir(parents=True)
    legacy_dir = user_home / ".local" / "share" / "opencode-companion" / "quick-worker"
    legacy_dir.mkdir(parents=True)

    (repo / "config" / "opencode.json").write_text('{"new": true}\n', encoding="utf-8")
    (repo / "plugins" / "index.ts").write_text("export default {}\n", encoding="utf-8")

    sentinels: dict[Path, bytes] = {
        cfg_home / "opencode.json": b'{"sentinel_old": true}\n',
        user_home / "AGENTS.md": b"sentinel-home-agents\n",
        legacy_dir / "AGENTS.md": b"sentinel-legacy-quick-agents\n",
        cfg_home / "agents" / "existing.md": b"sentinel-agent\n",
        cfg_home / "AGENTS.md": b"sentinel-global-agents\n",
    }
    for path, content in sentinels.items():
        path.write_bytes(content)
    return repo, cfg_home, user_home, sentinels


def _assert_sentinels_unchanged(
    cfg_home: Path,
    sentinels: dict[Path, bytes],
) -> None:
    for path, expected in sentinels.items():
        assert path.is_file(), f"sentinel disappeared: {path}"
        assert path.read_bytes() == expected, f"sentinel mutated on failed preflight: {path}"
    assert not (cfg_home / "opencode.json.bak-prev-sync").exists()
    assert not (cfg_home / "companion-install.json").exists()


def _insert_minimal_session(tx, session_id: str, **overrides) -> None:
    row = {
        "id": session_id,
        "engine": "claude",
        "role": "worker",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
    }
    row.update(overrides)
    cols = ", ".join(row.keys())
    placeholders = ", ".join("?" for _ in row)
    tx.execute(f"INSERT INTO sessions({cols}) VALUES ({placeholders})", tuple(row.values()))


def test_quick_worker_dir_is_outside_home_and_install_files_fails_loud_if_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gate G1a: agent_catalog.QUICK_WORKER_DIR sits outside $HOME, Phase A launchers stay unchanged,
    and opencode_server.install_files() preflights existence/writability before any mutation."""
    # Confirm imports resolve inside this worktree, never another checkout.
    assert Path(agent_catalog.__file__).resolve().parent == SCRIPTS_DIR
    assert Path(s.__file__).resolve().parent == SCRIPTS_DIR

    quick_dir = getattr(agent_catalog, "QUICK_WORKER_DIR", None)
    assert quick_dir == Path("/var/lib/opencode-companion/quick-worker")
    assert Path.home() not in quick_dir.parents
    assert quick_dir != Path.home()

    # Phase A invariant: zero launcher or MANAGED_QUICK_WORKER_DOCTRINE switch yet.
    legacy_dir = Path.home() / ".local" / "share" / "opencode-companion" / "quick-worker"
    assert oc_seat.QUICK_DIR == legacy_dir
    assert agent_catalog.MANAGED_QUICK_WORKER_DOCTRINE == str(legacy_dir / "AGENTS.md")
    assert oc_permission_preflight.QUICK_LOCATION != str(quick_dir)

    remedy = (
        "sudo install -d -o daniel347x -g daniel347x -m 0755 "
        "/var/lib/opencode-companion/quick-worker"
    )

    # 1. Missing directory -> fails loud before mutating any sentinel; never auto-creates or falls back.
    repo, cfg_home, user_home, sentinels = _stage_install_world(tmp_path / "missing_case")
    missing_dir = tmp_path / "missing_case" / "absent-quick-worker"
    assert not missing_dir.exists()
    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", missing_dir)
    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(
        s, "HOME", user_home
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        with pytest.raises((OSError, RuntimeError)) as missing_exc:
            s.install_files()
    assert remedy in str(missing_exc.value)
    assert not missing_dir.exists(), "install_files() must never auto-create missing QUICK_WORKER_DIR"
    _assert_sentinels_unchanged(cfg_home, sentinels)

    # 2. Non-directory file at target path -> fails loud before mutating any sentinel.
    repo2, cfg_home2, user_home2, sentinels2 = _stage_install_world(tmp_path / "not_dir_case")
    not_a_dir = tmp_path / "not_dir_case" / "regular-file"
    not_a_dir.write_text("not a directory\n", encoding="utf-8")
    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", not_a_dir)
    with patch.object(s, "REPO", repo2), patch.object(s, "CONFIG_HOME", cfg_home2), patch.object(
        s, "HOME", user_home2
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        with pytest.raises((OSError, RuntimeError)) as not_dir_exc:
            s.install_files()
    assert remedy in str(not_dir_exc.value)
    _assert_sentinels_unchanged(cfg_home2, sentinels2)

    # 3. Unwritable directory (0555) -> fails loud before mutating any sentinel and leaves zero remnants.
    if os.geteuid() != 0:
        repo3, cfg_home3, user_home3, sentinels3 = _stage_install_world(tmp_path / "unwritable_case")
        unwritable_dir = tmp_path / "unwritable_case" / "ro-quick-worker"
        unwritable_dir.mkdir(mode=0o755)
        unwritable_dir.chmod(0o555)
        try:
            monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", unwritable_dir)
            with patch.object(s, "REPO", repo3), patch.object(
                s, "CONFIG_HOME", cfg_home3
            ), patch.object(s, "HOME", user_home3), patch.object(
                s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}
            ):
                with pytest.raises((OSError, RuntimeError)) as ro_exc:
                    s.install_files()
            assert remedy in str(ro_exc.value)
            _assert_sentinels_unchanged(cfg_home3, sentinels3)
            assert list(unwritable_dir.iterdir()) == []
        finally:
            unwritable_dir.chmod(0o755)


def test_phase_a_carrier_staging_keeps_legacy_and_writes_exact_sha256_before_launcher_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gate G1a ([ap:R55UDZ] C9/C18): install_files() atomically dual-stages exact strict composer
    opencode_quick_doctrine UTF-8 bytes (matching prompt_sha256 and byte length) to BOTH
    QUICK_WORKER_DIR/AGENTS.md and legacy ~/.local/share/opencode-companion/quick-worker/AGENTS.md
    with zero .tmp remnants and zero sidecar manifest while Phase A launchers stay on the legacy path."""
    repo, cfg_home, user_home, _ = _stage_install_world(tmp_path)
    new_quick_dir = tmp_path / "staged-quick-worker"
    new_quick_dir.mkdir(mode=0o755)

    composed_worker = prompt_composer.compose("opencode_worker_doctrine", strict=True)
    composed_quick = prompt_composer.compose("opencode_quick_doctrine", strict=True)
    expected_worker_bytes = composed_worker["text"].encode("utf-8")
    expected_quick_bytes = composed_quick["text"].encode("utf-8")
    assert len(expected_quick_bytes) == composed_quick["bytes"]
    assert hashlib.sha256(expected_quick_bytes).hexdigest() == composed_quick["prompt_sha256"]

    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", new_quick_dir)
    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(
        s, "HOME", user_home
    ), patch.object(s, "rendered_agent_bytes", return_value={"a1.md": _fixture_agent("a1")}):
        assert s.install_files() is True
        assert s.install_files() is False  # idempotent second activation

    new_file = new_quick_dir / "AGENTS.md"
    legacy_file = user_home / ".local" / "share" / "opencode-companion" / "quick-worker" / "AGENTS.md"
    home_file = user_home / "AGENTS.md"

    assert new_file.is_file()
    assert legacy_file.is_file()
    assert home_file.is_file()

    new_bytes = new_file.read_bytes()
    legacy_bytes = legacy_file.read_bytes()
    home_bytes = home_file.read_bytes()

    assert new_bytes == expected_quick_bytes
    assert legacy_bytes == expected_quick_bytes
    assert new_bytes == legacy_bytes
    assert len(new_bytes) == composed_quick["bytes"]
    assert hashlib.sha256(new_bytes).hexdigest() == composed_quick["prompt_sha256"]
    assert hashlib.sha256(legacy_bytes).hexdigest() == composed_quick["prompt_sha256"]
    assert home_bytes == expected_worker_bytes
    assert hashlib.sha256(home_bytes).hexdigest() == composed_worker["prompt_sha256"]

    # Zero leaked markers, zero sidecar manifest, zero hidden temp remnants.
    for text in (new_bytes.decode("utf-8"), legacy_bytes.decode("utf-8"), home_bytes.decode("utf-8")):
        assert "<!-- @slot:" not in text
        assert "<!-- @end:" not in text
    assert not (cfg_home / "companion-install.json").exists()
    for folder in (new_quick_dir, legacy_file.parent, cfg_home / "agents"):
        assert [p.name for p in folder.iterdir() if p.name.startswith(".")] == [], (
            f"temporary remnant left in {folder}"
        )
    assert [p.name for p in user_home.iterdir() if p.name.startswith(".") and p.name != ".local"] == [], (
        f"temporary remnant left in {user_home}"
    )

    # Phase A launcher choices remain untouched on the pre-switch path.
    expected_legacy = Path.home() / ".local" / "share" / "opencode-companion" / "quick-worker"
    assert oc_seat.QUICK_DIR == expected_legacy
    assert agent_catalog.MANAGED_QUICK_WORKER_DOCTRINE == str(expected_legacy / "AGENTS.md")

    # Config backup preserved and plugin directory bundle written properly.
    installed_cfg = json.loads((cfg_home / "opencode.json").read_text(encoding="utf-8"))
    assert installed_cfg["new"] is True
    assert installed_cfg["plugins"] == [str((repo / "plugins").resolve())]


def test_phase_a_prompt_and_manager_overlay_contracts_preserve_newer_additions() -> None:
    """Gate G1a: repo prompts and Manager runtime overlays teach auto-armed canonical Room rings,
    fork seat report + covering stop without --close, and explicit Manager fork close while
    preserving all 16 strict composer profiles and newer overlay additions."""
    assert prompt_composer.check_all_profiles() == []

    qwd = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]
    cond = prompt_composer.compose("opencode_conductor", strict=True)["text"]
    oc_mgr = prompt_composer.compose("opencode_manager", strict=True)["text"]
    cc_mgr = prompt_composer.compose("claude_manager", strict=True)["text"]
    agy_mgr = prompt_composer.compose("agy_manager", strict=True)["text"]

    for label, text in (
        ("opencode_quick_doctrine", qwd),
        ("opencode_conductor", cond),
        ("opencode_manager", oc_mgr),
        ("claude_manager", cc_mgr),
        ("agy_manager", agy_mgr),
    ):
        assert "auto-arm" in text.lower(), f"{label} must explain auto-armed canonical Room rings"
        assert "custom `--key`" in text, f"{label} must warn against passing a custom --key on top"
        assert "RING: NOW" not in text and "RING: AT END" not in text

    for label, text in (
        ("opencode_manager", oc_mgr),
        ("claude_manager", cc_mgr),
        ("agy_manager", agy_mgr),
    ):
        assert "oc.sh seat report" in text, f"{label} must name fork oc.sh seat report"
        assert "oc.sh card --done --covers M-" in text, f"{label} must name fork covering stop"
        assert "oc.sh seat close" in text, f"{label} must name explicit fork close"

    # Preserve recent e4bd4fc7a overlay additions verbatim.
    claude_overlay = (REPO_ROOT / "agents" / "prompts" / "overlays" / "claude_manager_runtime.md").read_text(
        encoding="utf-8"
    )
    agy_overlay = (REPO_ROOT / "agents" / "prompts" / "overlays" / "agy_manager_runtime.md").read_text(
        encoding="utf-8"
    )
    assert 'oc.sh seat quick --socket "[ap:JOB]" --helper --no-wait' in claude_overlay
    assert 'oc.sh seat quick --agent AGENT --socket "[ap:JOB]"' in agy_overlay


def test_state_next_step_stop_note_additive_floors_keep_prior_readers_compatible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gate G4a ([ap:MSEP8A]): additive schema-only Step 11 (sessions.stop_note TEXT) preserves
    Step 10 app_act and compatibility floors 9, keeps unmigrated Step-10 Room reads valid under
    Phase A code before Act 1 ensure, upgrades cleanly without backfill, and keeps v9/v10 readers
    compatible after ensure."""
    assert Path(state_schema.__file__).resolve().parents[2] == SCRIPTS_DIR
    assert Path(engine_store.__file__).resolve().parents[1] == SCRIPTS_DIR

    # Step 10 (app_act) stays verbatim at index 9; Step 11 appends stop_note TEXT.
    assert len(state_schema.STATE_SCHEMA) == 11
    assert state_schema.STATE_SCHEMA[9] == ("ALTER TABLE sessions ADD COLUMN app_act TEXT",)
    assert state_schema.STATE_SCHEMA[10] == ("ALTER TABLE sessions ADD COLUMN stop_note TEXT",)
    assert engine_store.SCHEMA_CODE_VERSIONS["state"] == (11, "kept")

    db_path = tmp_path / "phase_a_upgrade.sqlite3"
    with Store.open(db_path, create=True) as store:
        # 1. Start at Step 10 (unmigrated T1 state: Phase A code pushed, before Manager Act 1 ensure).
        assert store.schema("state", state_schema.STATE_SCHEMA[:10], min_writer_version=9, min_reader_version=9) == 10
        with store.write("state") as tx:
            _insert_minimal_session(tx, "pre-note-writer", app_act="note_writer")
            _insert_minimal_session(tx, "pre-ordinary", app_act=None)

        pre_cols = [r["name"] for r in store.read("PRAGMA table_info(sessions)")]
        assert "app_act" in pre_cols
        assert "stop_note" not in pre_cols

        # Unmigrated Phase A Room reads MUST succeed with zero 'no such column: stop_note' error.
        room = Room.over(store)
        pre_res = room.session("pre-note-writer", live=False)
        assert pre_res["ok"] is True
        assert pre_res["data"]["app_act"] == "note_writer"
        assert "stop_note" not in pre_res["data"]
        open_res = room.open_sessions()
        assert open_res["ok"] is True
        assert {item["id"] for item in open_res["items"]} == {"pre-note-writer", "pre-ordinary"}

        # 2. Manager Act 1 runs state.schema.ensure(store) -> upgrades cleanly to Step 11, floors 9/9.
        assert state_schema.ensure(store) == 11
        assert state_schema.ensure(store) == 11  # idempotent
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (11, 9, 9)

        # Verify stop_note column metadata (nullable TEXT, zero SQL default, zero new index).
        info = {r["name"]: r for r in store.read("PRAGMA table_info(sessions)")}
        assert len(info) == 52
        sn = info["stop_note"]
        assert sn["type"] == "TEXT" and sn["notnull"] == 0 and sn["dflt_value"] is None and sn["pk"] == 0
        sess_indexes = {r["name"] for r in store.read("PRAGMA index_list(sessions)") if r["origin"] == "c"}
        assert all("stop_note" not in idx for idx in sess_indexes)

        # Pre-existing rows keep app_act intact and read stop_note=None with zero guessed backfill.
        rows = store.read("SELECT id, app_act, stop_note FROM sessions ORDER BY id")
        assert [(r["id"], r["app_act"], r["stop_note"]) for r in rows] == [
            ("pre-note-writer", "note_writer", None),
            ("pre-ordinary", None, None),
        ]

        # Post-migration explicit insert (simulating Phase A sessions._insert_row without stop_note) lands NULL.
        with store.write("state") as tx:
            _insert_minimal_session(tx, "post-phase-a")
        assert store.read("SELECT stop_note FROM sessions WHERE id = 'post-phase-a'")[0]["stop_note"] is None

    # 3. Prior v10 and v9 residents pass Store.reader floor checks with zero StaleBuildError.
    for prior_ver in (10, 9):
        monkeypatch.setitem(engine_store.SCHEMA_CODE_VERSIONS, "state", (prior_ver, "kept"))
        with Store.reader(db_path, raise_on_stale=True) as reader:
            reader.check_reader_floors()
            got = reader.read("SELECT id, app_act FROM sessions WHERE id = 'pre-note-writer'")[0]
            assert (got["id"], got["app_act"]) == ("pre-note-writer", "note_writer")

    # 4. Monotonic floor preservation: ensure() never lowers recorded floors.
    with Store.memory() as mem:
        mem.schema("state", state_schema.STATE_SCHEMA, min_writer_version=11, min_reader_version=11)
        assert state_schema.ensure(mem) == 11
        floor_row = mem.read(
            "SELECT min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]
        assert (floor_row["min_writer_version"], floor_row["min_reader_version"]) == (11, 11)

    # 5. Phase A strict gate: zero stop_note queries/readers/writers in production engine modules.
    for rel in (
        "scripts/engine/room.py",
        "scripts/engine/state/sessions.py",
        "scripts/engine/msg/worker.py",
        "scripts/oc_card.py",
        "scripts/oc_seat.py",
    ):
        assert "stop_note" not in (REPO_ROOT / rel).read_text(encoding="utf-8"), (
            f"Phase A must have zero stop_note queries/writers in {rel}"
        )
