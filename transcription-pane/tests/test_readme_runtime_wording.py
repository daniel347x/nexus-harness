"""Keep maintained App operating instructions aligned with the current owners."""

from pathlib import Path


README = Path(__file__).resolve().parents[1] / "README.md"


def _bridge_section():
    return README.read_text(encoding="utf-8").split(
        "### NEXUS document view bridge", 1
    )[1].split("### View: NEXUS documents", 1)[0]


def test_bridge_renderer_instructions_use_published_commit_assets():
    text = _bridge_section()
    for retired in (
        "pane-glimpse.json",
        "nexus_checkout",
        "tonight's B1 worktree",
        "defaults to `/mnt/e/",
    ):
        assert retired not in text
    for current in (
        "/src/nexus/<N>/",
        "workflowy-glimpse-cache/",
        "newest locally published",
        "server-executing Python",
        "startup pair",
        "explicit page pins",
        "resident Python",
    ):
        assert current in text


def test_bridge_activation_does_not_teach_a_manager_turn_wait():
    text = _bridge_section().split("**Activation:**", 1)[1]
    for retired in (
        "set this local, uncommitted JSON",
        "**in the background**",
        "when that turn ends",
        "existing quiet gate can proceed",
    ):
        assert retired not in text
    for current in (
        "start.sh restart",
        "FIRST",
        "desktop",
        "/m",
        "one-time",
        "in-flight mutation",
        "does not wait for a Manager turn",
        "retry explicitly",
        "running ancestry",
    ):
        assert current in text


def test_boom_api_note_counts_the_request_without_claiming_a_restart_wait():
    text = README.read_text(encoding="utf-8").split(
        "- `POST /api/boom`", 1
    )[1].split("- `GET /api/claude/subagents`", 1)[0]
    assert "`oc.sh view --json` children" not in text
    assert "`start.sh restart` waits for it" not in text
    for current in (
        "in-flight HTTP mutation",
        "/api/boom request in flight",
        "refuses that attempt",
        "retry explicitly",
        "not all background Boom work",
    ):
        assert current in text


def test_view_and_lightbox_narrative_name_selected_commit_routes():
    raw = README.read_text(encoding="utf-8")
    view = raw.split("### View: NEXUS documents", 1)[1].split(
        "**Refresh activity while View waits:**", 1
    )[0]
    lightbox = raw.split("### View: images, the lightbox", 1)[1].split(
        "- **Map before mount:**", 1
    )[0]
    for text in (view, lightbox):
        assert "/nexus-md/" not in text
        assert "/src/nexus/<N>/" in text
        assert "selected published" in text


def test_table_renderer_activation_does_not_teach_a_live_checkout_reload():
    text = README.read_text(encoding="utf-8").split(
        "**Tables** follow the shared renderer", 1
    )[1].split("On the desktop it opens in place", 1)[0]
    assert "needs only a View reload" not in text
    assert "serves the checkout live" not in text
    for current in (
        "publish the NEXUS change",
        "restart FIRST",
        "desktop and `/m`",
        "actual resident and page-source ancestry",
    ):
        assert current in text


def test_view_maintainer_activation_uses_published_assets_not_a_local_setting():
    text = README.read_text(encoding="utf-8").split(
        "- Groups, Docks and symbols need a Workflowy tab", 1
    )[1].split("### 💥 Boom in View", 1)[0]
    for retired in ("pane-glimpse.json", "B1 worktree", "point it back at main"):
        assert retired not in text
    for current in (
        "commit-addressed route",
        "restart FIRST",
        "published NEXUS assets",
        "desktop and `/m`",
        "daemon with `include_rows`",
    ):
        assert current in text
