"""No long poll, no launch-file mtime generation, no activity/cards/RAM cache in the App or V2.

`[ap:OZQN5X]` Fail 3 and its sweep: the App reads Room, the engines' records and MarkStore per
request, so the named holds and caches of the retired design must be gone from every file the sweep
names. Each assertion reads the module's own code (names, attributes, keyword arguments and route
string literals) rather than its prose, and `st_mtime` keeps exactly two HTTP jobs: the static
asset's RFC 9110 validators and `/api/files/meta`'s displayed mtime.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

import pytest

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def named_code(path):
    """Every identifier the module's code names: names, attributes, def names, kwargs, route strings."""
    found = set()
    for node in ast.walk(ast.parse((PANE.parent / path).read_text())):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.arg):
            found.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/"):
            found.add(node.value)
    return found


RETIRED = {
    "transcription-pane/server.py": {
        "CARDS_HOLD_MAX", "CARDS_TIMEOUT_MS", "LEASE_SECONDS", "FRESH_SECONDS", "PaneHTTPServer",
        "OC_MANAGER_V2_BASE", "_cards_route", "_v2_proxy", "paneActivity", "_image_sizes",
        "_claude_origin", "hub_mark_projection", "get_hub", "mark_snapshot", "ready_snapshot",
        "/api/cards", "/api/active-session", "/api/pane-activity", "/api/tool-selection",
        "/api/focus-request", "/api/opencode/activity", "/oc/",
    },
    "transcription-pane/claude_launch.py": {
        "PaneLaunchClient", "next_session_number", "_run_agy_launch", "_request_launch", "st_mtime",
    },
    "transcription-pane/claude_live.py": {
        "st_mtime", "RECONNECT_OBSERVER_BUDGET", "HOST_GAP_PAUSE_SECONDS", "_through_gap",
        "_host_generation_cutoff", "_successors", "_record_recency",
    },
    "transcription-pane/opencode_programs.py": {
        "ACTIVITY_SECONDS", "ACTIVITY_RETRY", "ACTIVITY_TOTAL", "activity_cond", "_active_map",
        "turn_cache", "project_turn_truth", "_activity_read", "oc_meta", "running_calls",
        "last_idle", "session_card",
    },
    "transcription-pane/claude_accounts.py": {
        "STATUS_TTL", "PENDING_TTL", "_snapshot_cache", "STATUS_TIMEOUT", "RESTART_TIMEOUT",
        "_proc_start", "_spawn", "_manager_uuid", "_read_lifecycle",
    },
    "transcription-pane/standing_agents.py": {"STATUS_SECONDS", "LOG_SECONDS", "health_snapshot"},
    "transcription-pane/glimpse_client.py": {
        "REFRESH_ACTIVITY_FRESH_FOR_MS", "advance_refresh_activity", "WORKFLOWY_BROKER_DIAL_HOST",
        "XDG_STATE_HOME",
    },
    "transcription-pane/cloudflare_access.py": {
        "FETCH_TIMEOUT_SECONDS", "KEYS_MAX_AGE_SECONDS", "REFETCH_GAP_SECONDS",
    },
    "transcription-pane/read_aloud.py": {"RETRY_DELAYS", "TOUCH_SECONDS"},
    "manager-v2/reader.py": {
        "wait_s", "_cond", "inspect_process_fds", "is_program_archived_or_sealed",
        "is_manager_session", "_ensure_room_enrichment", "copy_provenance", "infer_copy",
    },
    "manager-v2/server.py": {"wait_s", "inspect_process_fds", "_v2_proxy", "_check_write_origin"},
}

SWEPT = tuple(RETIRED)


@pytest.mark.parametrize("path", SWEPT)
def test_no_retired_cache_or_long_poll_in_the_swept_files(path):
    found = named_code(path) & RETIRED[path]
    assert not found, f"{path} still names {sorted(found)}"


def test_no_long_poll_wait_anywhere_in_the_app_or_v2():
    for path in SWEPT:
        code = named_code(path)
        assert not code & {"wait_s", "_cond", "wait_for", "activity_cond"}, path
        assert "sleep" not in code, f"{path} sleeps"
        for node in ast.walk(ast.parse((PANE.parent / path).read_text())):
            if isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                assert name not in ("sleep", "wait", "wait_for", "settimeout"), f"{path}: {ast.dump(node.func)}"
                assert "timeout" not in {kw.arg for kw in node.keywords}, f"{path}: a timeout= argument"


def test_no_launch_mtime_or_generation_fallback():
    for path in ("transcription-pane/claude_launch.py", "transcription-pane/claude_live.py"):
        code = named_code(path)
        assert "st_mtime" not in code and "st_mtime_ns" not in code, path
        text = (PANE.parent / path).read_text()
        assert "launch.json" not in text, path


def test_provider_keys_have_no_timeout_or_key_age():
    code = named_code("transcription-pane/cloudflare_access.py")
    assert not code & {"FETCH_TIMEOUT_SECONDS", "KEYS_MAX_AGE_SECONDS", "REFETCH_GAP_SECONDS"}
    text = (PANE.parent / "transcription-pane/cloudflare_access.py").read_text()
    assert "LEEWAY_SECONDS = 60" in text, "RFC 7519 clock-skew leeway is the one kept time rule"


def test_st_mtime_survives_only_for_http_static_and_display_mtime():
    path = PANE / "server.py"
    source = path.read_text()
    tree = ast.parse(source)
    ranges = [(node.lineno, node.end_lineno, node.name) for node in ast.walk(tree)
              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    allowed = {"file_meta", "_files_route"}
    for number, line in enumerate(source.splitlines(), start=1):
        if "st_mtime" not in line:
            continue
        owners = [(end - start, name) for start, end, name in ranges if start <= number <= end]
        _, innermost = min(owners)
        assert innermost in allowed, f"server.py:{number} reads st_mtime inside {innermost}"
