"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P5 (AT-AP08, AT-AP09).

LOCKED contract: [ap:TYHEJP] rev 5 (§0 Preserved Policy #4 D6, §2.2–§2.3, §4 AP-P5 H21 Gate,
§5 AT-AP08/AT-AP09, §6.5 C1/C2/C3/C12/C13/C15/C18).
- AT-AP08: `agents/agent/` directory, `scripts/build_manager_gpt_agent.py`, and
  `scripts/build_manager_quick_agent.py` deleted; `opencode_server.rendered_agent_bytes()`
  renders exact 117 OpenCode agents in memory starting with `agent_catalog.MANAGED_AGENT_HEADER`
  (zero of 27 claude-code or 2 antigravity agents), single-quotes YAML descriptions cleanly,
  and proves `manager`, `conductor`, `manager-gpt`, and `manager-quick` parity;
  `install_files()` AND `probe_candidate_config()` witnesses unlink stale D6-excluded `.md`
  unconditionally, unlink removed companion-managed `.md` carrying `MANAGED_AGENT_HEADER`,
  preserve foreign `.md` lacking `MANAGED_AGENT_HEADER` byte-for-byte, and write zero
  `companion-install.json` sidecar; `boom_bridge._cast_problem` / `_cast` read `agent_catalog`.
- AT-AP09: Throwaway OpenCode live proof (`H21` Gate) — once H21 is landed,
  `bash scripts/restart_oc_server.sh --check` exits `0` with zero diagnostics and exact 12
  `COMPANION_EXPECTED_PLUGIN_IDS`.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
AGENTS_DIR = REPO / "agents" / "agent"
AGENTS_TOML = REPO / "config" / "agents.toml"


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_agent_catalog():
    _ensure_paths(SCRIPTS)
    try:
        return importlib.import_module("agent_catalog")
    except ImportError as exc:
        pytest.fail(f"missing scripts/agent_catalog.py (AP-P2): {exc}")


# ---------------------------------------------------------------------------
# AT-AP08 · D6 exclusion, H21 staging parity, removed-agent cleanup, boom_bridge
# ---------------------------------------------------------------------------

def test_at_ap08_legacy_agent_files_and_builders_deleted_and_117_rendered_in_memory():
    """AT-AP08: agents/agent/, build_manager_gpt_agent.py, and build_manager_quick_agent.py are
    deleted; opencode_server.rendered_agent_bytes() renders exact 117 OpenCode agents in memory
    beginning with MANAGED_AGENT_HEADER and zero D6-excluded agents."""
    ac = _import_agent_catalog()
    _ensure_paths(SCRIPTS)
    import opencode_server as s

    assert not AGENTS_DIR.exists(), f"AP-P5 must delete {AGENTS_DIR}"
    assert not (SCRIPTS / "build_manager_gpt_agent.py").exists(), "build_manager_gpt_agent.py must be deleted in AP-P5"
    assert not (SCRIPTS / "build_manager_quick_agent.py").exists(), "build_manager_quick_agent.py must be deleted in AP-P5"
    assert not hasattr(s, "claude_code_only"), "opencode_server.claude_code_only regex scraper must be deleted in AP-P5"

    rendered = s.rendered_agent_bytes()
    assert len(rendered) == 117, f"expected 117 OpenCode agents, got {len(rendered)}"

    hdr_bytes = ac.MANAGED_AGENT_HEADER.encode("utf-8")
    claude_names = {f"{spec.name}.md" for spec in ac.claude_only_agents()}
    agy_names = {f"{spec.name}.md" for spec in ac.antigravity_agents()}
    assert len(claude_names) == 27 and len(agy_names) == 2
    assert not (set(rendered) & claude_names), f"D6 violation: Claude-only agents rendered: {set(rendered) & claude_names}"
    assert not (set(rendered) & agy_names), f"D6 violation: Antigravity agents rendered: {set(rendered) & agy_names}"

    for fname, raw in rendered.items():
        assert isinstance(raw, bytes), f"{fname} must be bytes"
        assert raw.startswith(hdr_bytes), f"{fname} missing MANAGED_AGENT_HEADER"
        text = raw.decode("utf-8")
        # Frontmatter closes cleanly and description is single-line single-quoted YAML scalar
        end_fm = text.find("\n---\n", len(ac.MANAGED_AGENT_HEADER))
        assert end_fm > 0, f"{fname} frontmatter did not close"
        fm = text[len(ac.MANAGED_AGENT_HEADER):end_fm]
        assert re.search(r"^description:\s*'[^']*(''[^']*)*'$", fm, re.M), (
            f"{fname} description must be single-quoted YAML scalar"
        )

    # Parity witnesses for the 4 special OpenCode agents (valid in both H21 interim and H22)
    mgr_text = rendered["manager.md"].decode("utf-8")
    assert "# CONVERSATION CONTINUITY AGENT" in mgr_text

    cond_text = rendered["conductor.md"].decode("utf-8")
    assert "You are the CONDUCTOR of a program" in cond_text

    gpt_text = rendered["manager-gpt.md"].decode("utf-8")
    assert "### Filesystem, Shell and Search" in gpt_text
    assert "# CONVERSATION CONTINUITY AGENT" in gpt_text
    # Bridge sits immediately before ### Filesystem, Shell and Search
    idx_bridge_anchor = gpt_text.index("### Filesystem, Shell and Search")
    assert idx_bridge_anchor > gpt_text.index("# CONVERSATION CONTINUITY AGENT")

    mq_text = rendered["manager-quick.md"].decode("utf-8")
    assert "# You were started by the Manager" in mq_text
    assert "# Quick Worker Instructions" in mq_text


def test_at_ap08_install_files_and_probe_cleanup_predicate_preserves_foreign_md(tmp_path):
    """AT-AP08 (Item 6 · C1/C2/C3/C12/C13/C15/C18):
    (i) stale Claude-only .md WITHOUT MANAGED_AGENT_HEADER unlinked unconditionally,
    (ii) removed companion-managed OpenCode .md WITH MANAGED_AGENT_HEADER unlinked,
    (iii) foreign/user-managed .md WITHOUT MANAGED_AGENT_HEADER preserved byte-for-byte,
    (iv) zero companion-install.json sidecar manifest."""
    ac = _import_agent_catalog()
    _ensure_paths(SCRIPTS)
    import opencode_server as s

    home_cfg = tmp_path / "home_cfg"
    user_home = tmp_path / "user_home"
    (home_cfg / "agents").mkdir(parents=True)
    (home_cfg / "plugins").mkdir(parents=True)
    user_home.mkdir()
    (home_cfg / "opencode.json").write_text('{"old": true}', encoding="utf-8")

    # Seed pre-existing files in ~/.config/opencode/agents/
    stale_claude = home_cfg / "agents" / "quick-opus55-max.md"
    stale_claude.write_text("---\nmodel: anthropic/claude-opus-5-5#max\n---\nold pre-H21 claude copy\n", encoding="utf-8")

    stale_agy = home_cfg / "agents" / "quick-neon-xhigh.md"
    stale_agy.write_text("---\nmodel: antigravity/gemini-4-neon#xhigh\n---\nstale agy\n", encoding="utf-8")

    removed_managed = home_cfg / "agents" / "removed-companion-agent.md"
    removed_managed.write_text(
        ac.MANAGED_AGENT_HEADER + "description: 'removed'\nmode: subagent\n---\nbody\n",
        encoding="utf-8",
    )

    foreign = home_cfg / "agents" / "my-personal-agent.md"
    foreign_bytes = b"---\ndescription: 'User custom agent'\nmode: subagent\n---\nDo not delete me.\n"
    foreign.write_bytes(foreign_bytes)

    with patch.object(s, "CONFIG_HOME", home_cfg), patch.object(s, "HOME", user_home):
        changed1 = s.install_files()
        assert changed1 is True
        changed2 = s.install_files()
        assert changed2 is False, "second install_files() run must be idempotent"

    # (i) D6-excluded files unlinked unconditionally (even without MANAGED_AGENT_HEADER)
    assert not stale_claude.exists(), "D6 violation: stale quick-opus55-max.md survived install_files()"
    assert not stale_agy.exists(), "D6 violation: stale quick-neon-xhigh.md survived install_files()"

    # (ii) Removed companion-managed OpenCode agent unlinked via MANAGED_AGENT_HEADER
    assert not removed_managed.exists(), "removed companion-managed .md carrying MANAGED_AGENT_HEADER must be unlinked"

    # (iii) Foreign user-managed .md preserved byte-for-byte
    assert foreign.is_file() and foreign.read_bytes() == foreign_bytes, "foreign .md must survive untouched"

    # (iv) Zero sidecar manifest
    assert not (home_cfg / "companion-install.json").exists(), "companion-install.json sidecar must not exist"

    # Exact 117 desired + 1 foreign = 118 .md files
    installed_names = {p.name for p in (home_cfg / "agents").glob("*.md")}
    assert len(installed_names) == 118 and "my-personal-agent.md" in installed_names

    # Verify probe_candidate_config() applies the exact same cleanup predicate
    staged = tmp_path / "probe_stage"
    # Re-seed removed-managed + stale-claude in home_cfg to verify probe_candidate_config strips both from staged
    stale_claude.write_text("stale claude\n", encoding="utf-8")
    removed_managed.write_text(ac.MANAGED_AGENT_HEADER + "description: 'old'\nmode: subagent\n---\n", encoding="utf-8")

    observed: dict[str, object] = {}

    def _inspect_probe(*args, **kwargs):
        agents_dir = staged / "config" / "opencode" / "agents"
        observed["names"] = {p.name for p in agents_dir.glob("*.md")}
        observed["foreign_bytes"] = (agents_dir / "my-personal-agent.md").read_bytes()
        return Mock(stdout="inert-test-stops-before-process-start")

    with patch.object(s, "CONFIG_HOME", home_cfg), patch.object(s, "HOME", user_home), \
         patch.object(s.tempfile, "mkdtemp", return_value=str(staged)), \
         patch.object(s.subprocess, "run", side_effect=_inspect_probe), \
         patch.object(s.subprocess, "Popen") as popen:
        s.probe_candidate_config()
        popen.assert_not_called()

    assert "quick-opus55-max.md" not in observed["names"]
    assert "removed-companion-agent.md" not in observed["names"]
    assert "my-personal-agent.md" in observed["names"]
    assert observed["foreign_bytes"] == foreign_bytes


def test_at_ap08_boom_bridge_uses_agent_catalog_without_agent_md_files():
    """AT-AP08: boom_bridge._cast_problem and _cast read agent_catalog directly without
    _description_pointer or agents/agent/*.md globs."""
    _import_agent_catalog()
    _ensure_paths(SCRIPTS, PANE)
    import boom_bridge

    assert not hasattr(boom_bridge, "_description_pointer"), "boom_bridge._description_pointer must be deleted in AP-P5"
    assert boom_bridge._cast_problem("quick-sol61-high") is None
    assert boom_bridge._cast_problem("quick-neon-xhigh") is None
    prob_62 = boom_bridge._cast_problem("quick-sol62-high")
    assert prob_62 is not None and ("6.2" in prob_62 or "not" in prob_62.lower() or "use" in prob_62.lower())
    prob_ret = boom_bridge._cast_problem("quick-glm53-flashx")
    assert prob_ret is not None and ("retired" in prob_ret.lower() or "use" in prob_ret.lower())
    assert boom_bridge._cast_problem("nonexistent-agent-xyz") is not None


# ---------------------------------------------------------------------------
# AT-AP09 · Throwaway OpenCode live proof (H21 Gate)
# ---------------------------------------------------------------------------

def test_at_ap09_restart_oc_server_check_live_throwaway_probe():
    """AT-AP09 (H21 Gate): once H21 is landed (agent_catalog active, agents/agent/ deleted),
    `bash scripts/restart_oc_server.sh --check` exits 0 with zero config diagnostics and exact
    12 COMPANION_EXPECTED_PLUGIN_IDS."""
    _import_agent_catalog()
    assert AGENTS_TOML.is_file(), f"missing {AGENTS_TOML}"
    assert not AGENTS_DIR.exists(), f"H21 not yet landed: {AGENTS_DIR} still exists"

    _ensure_paths(SCRIPTS)
    import opencode_server as s

    assert len(s.COMPANION_EXPECTED_PLUGIN_IDS) == 12, (
        f"expected exact 12 COMPANION_EXPECTED_PLUGIN_IDS, got {len(s.COMPANION_EXPECTED_PLUGIN_IDS)}"
    )

    proc = subprocess.run(
        ["bash", str(SCRIPTS / "restart_oc_server.sh"), "--check"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, (
        f"restart_oc_server.sh --check failed (exit {proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout[-3000:]}\nSTDERR:\n{proc.stderr[-3000:]}"
    )
    combined = proc.stdout + "\n" + proc.stderr
    assert "configuration normalization diagnostic" not in combined.lower()
    assert "failed to load plugin" not in combined.lower()
