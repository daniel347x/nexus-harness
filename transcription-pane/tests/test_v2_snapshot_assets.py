"""The in-process V2 join keeps dynamic modules and the shared tag filter on the requested snapshot."""
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "scripts", ROOT / "transcription-pane"):
    sys.path.insert(0, str(path))

import server


def test_pinned_v2_dynamic_import_and_shared_core_use_the_same_snapshot(tmp_path):
    snapshots = {}
    for commit, label in (("a" * 40, "A"), ("b" * 40, "B")):
        root = tmp_path / commit
        pane = root / "transcription-pane/static"
        v2 = root / "manager-v2/static"
        pane.mkdir(parents=True)
        v2.mkdir(parents=True)
        (pane / "tag-filter.js").write_text("// shared pane core " + label + "\n")
        (v2 / "tag-filter.js").write_text("// wrong duplicate " + label + "\n")
        (v2 / "app.js").write_text('export const core = import("./tag-filter.js");\n')
        (v2 / "style.css").write_text("/* V2 style " + label + " */\n")
        snapshots[commit] = root
    replies, resolved = [], []

    def resolve(repository, commit, pinned_attr):
        resolved.append((repository, commit, pinned_attr))
        return snapshots[commit]

    handler = SimpleNamespace(command="GET", _resolve_commit_root=resolve,
        _send=lambda code, body, *args, **kwargs: replies.append((code, body)),
        _json=lambda code, body: replies.append((code, body)))
    for commit, label in (("a" * 40, "A"), ("b" * 40, "B")):
        app_url = "/src/companion/" + commit + "/v2/app.js"
        server.Handler._companion_asset_file(handler, app_url)
        assert replies[-1] == (200, b'export const core = import("./tag-filter.js");\n')
        core_url = urljoin(app_url, "./tag-filter.js")
        server.Handler._companion_asset_file(handler, core_url)
        assert replies[-1] == (200, ("// shared pane core " + label + "\n").encode())
        server.Handler._companion_asset_file(handler, "/src/companion/" + commit + "/v2/style.css")
        assert replies[-1] == (200, ("/* V2 style " + label + " */\n").encode())
    assert [commit for _, commit, _ in resolved] == ["a" * 40] * 3 + ["b" * 40] * 3


def test_in_process_tag_filter_is_the_single_pane_core(tmp_path, monkeypatch):
    v2 = importlib.import_module("manager-v2.server")
    assert v2.TAG_FILTER_CORE == ROOT / "transcription-pane/static/tag-filter.js"
    core = tmp_path / "pane-core.js"
    core.write_text("// shared current pane core\n")
    monkeypatch.setattr(v2, "TAG_FILTER_CORE", core)
    replies = []
    handler = SimpleNamespace(command="GET",
        _send=lambda code, body, *args, **kwargs: replies.append((code, body)),
        _json=lambda code, body: replies.append((code, body)))
    assert v2.dispatch(handler, "/v2/tag-filter.js", "") is True
    assert replies == [(200, b"// shared current pane core\n")]
