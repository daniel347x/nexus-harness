"""Immutable W4-C rev 2 planted proofs of the implementation's real static guards.

The contract names the guard module, not new scanner function names. Discover its
scanners by their source vocabulary and existing list-of-diagnostics convention
instead of requiring an invented public guard API.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import test_engine_guards as guards
from test_engine_guards import planted


TOKENS = ("entry.json", "run.json", "program.json", "generation.json", "json_extract",
          "cache_sweep", "self.kept", "self.operations", "save_run", "cache.lock")


def scanners():
    result = []
    for name, function in vars(guards).items():
        if not inspect.isfunction(function) or function.__module__ != guards.__name__ or name.startswith("test_"):
            continue
        source = inspect.getsource(function)
        if any(token in source for token in TOKENS):
            params = list(inspect.signature(function).parameters.values())
            required = [param for param in params if param.default is inspect.Parameter.empty
                        and param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
            if len(required) <= 2 and params:
                result.append(function)
    return result


def invoke(function, repo):
    """Adapt only file-scope arguments, following the guard module's existing convention."""
    paths = {
        "repo": repo, "root": repo, "scripts": repo / "scripts", "engine": repo / "scripts" / "engine",
        "prog": repo / "scripts" / "engine" / "prog", "pane": repo / "transcription-pane",
    }
    params = list(inspect.signature(function).parameters.values())
    required = [param for param in params if param.default is inspect.Parameter.empty
                and param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if len(required) == 2 and all(param.name in paths for param in required):
        answer = function(*(paths[param.name] for param in required))
        assert isinstance(answer, list), function.__name__
        return answer
    if len(required) > 1:
        pytest.fail(f"The guard needs an unsupported scope adapter: {function.__name__}")
    first = params[0].name
    if first in paths:
        candidates = [paths[first]]
    else:
        # A file scanner may name its argument simply path; try existing scopes,
        # never fabricate a scanner or swallow a diagnostic.
        candidates = [*paths.values(), repo / "scripts" / "oc_view_cache.py",
                      repo / "scripts" / "oc_socket_wait.py",
                      repo / "transcription-pane" / "boom_bridge.py"]
    found, called = [], False
    for path in candidates:
        try:
            answer = function(path)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            continue
        assert isinstance(answer, list), function.__name__
        assert all(isinstance(item, str) for item in answer), function.__name__
        called = True
        found.extend(answer)
    assert called, f"The real scanner could not read any valid scope: {function.__name__}"
    return found


def test_w4c_static_guards_bite_on_planted_violations(planted, monkeypatch):
    checks = scanners()
    assert checks, "The W4-C negative-postcondition scanners have not been implemented."
    assert guards.OWNERS.get("prog") == "prog"
    assert guards.store_file_openers(guards.REPO, guards.ENGINE) == []
    for function in checks:
        assert invoke(function, guards.REPO) == [], function.__name__
    scripts, pane = planted / "scripts", planted / "transcription-pane"
    pane.mkdir()
    (scripts / "engine" / "prog").mkdir(exist_ok=True)
    clean_files = {
        scripts / "oc_view_cache.py": "def choose_action():\n    return None\n",
        scripts / "oc_socket_wait.py": "def boom_wait():\n    return 0\n",
        pane / "boom_bridge.py": "class BoomBridge:\n    pass\n",
    }
    for path, content in clean_files.items():
        path.write_text(content, encoding="utf-8")
    # Point global-scope scanners at the same planted root as argument-scope scanners.
    monkeypatch.setattr(guards, "REPO", planted)
    monkeypatch.setattr(guards, "SCRIPTS", scripts)
    monkeypatch.setattr(guards, "ENGINE", scripts / "engine")
    base = {function: invoke(function, planted) for function in checks}
    assert all(not rows for rows in base.values()), base
    probes = []
    for directory in (scripts, pane):
        for name in ("entry.json", "run.json", "program.json"):
            probes.append((directory / "arbitrary_boom_reader.py",
                           f"from pathlib import Path\nvalue = (Path('view-summaries/v2/p/runs/r') / {name!r}).read_text()\n"))
        probes.append((directory / "arbitrary_boom_reader.py",
                       "from pathlib import Path\npublished = (Path('boom-research/r') / 'generation.json').is_file()\n"))
    probes.extend([
        (scripts / "engine" / "prog" / "boom.py",
         "def query(tx):\n    return tx.execute(\"SELECT json_extract(detail_json, '$.state') FROM prog_boom_runs\")\n"),
        (scripts / "oc_view_cache.py", "def cache_sweep(root):\n    return None\n"),
        (scripts / "arbitrary_boom_reader.py", "from oc_view_cache import cache_sweep\ncache_sweep(root)\n"),
        (pane / "boom_bridge.py", "class BoomBridge:\n    def __init__(self):\n        self.kept = {}\n"),
        (pane / "boom_bridge.py", "class BoomBridge:\n    def __init__(self):\n        self.operations = {}\n"),
        (scripts / "oc_socket_wait.py", "def boom_wait(cache, run):\n    cache.save_run('r', run)\n"),
        (scripts / "oc_socket_wait.py", "def boom_wait(cache):\n    with cache.lock():\n        pass\n"),
    ])
    for path, content in probes:
        existed = path.exists()
        original = path.read_text(encoding="utf-8") if existed else None
        path.write_text(content, encoding="utf-8")
        try:
            hits = {function.__name__: invoke(function, planted) for function in checks}
            assert any(hits.values()), (path.relative_to(planted), content, hits)
            assert any(path.name in diagnostic for rows in hits.values() for diagnostic in rows), hits
        finally:
            if existed:
                path.write_text(original, encoding="utf-8")
            else:
                path.unlink()
    # These stores and similarly named functions are expressly not Boom authority.
    exclusions = {
        scripts / "oc_telemetry.py": "def cache_sweep(root):\n    return None\n",
        scripts / "oc_view_find.py": "from pathlib import Path\np = Path('view-find/find-abc.json').read_text()\n",
        scripts / "memory" / "vectors.py": "from pathlib import Path\np = Path('index.generation.json').is_file()\n",
        scripts / "desk" / "reader.py": "from pathlib import Path\np = Path('desk/runs/DK-001/run.json').read_text()\n",
        scripts / "backup" / "reader.py": "from pathlib import Path\np = Path('backup/daily-run.json').read_text()\n",
        scripts / "claims" / "reader.py": "from pathlib import Path\np = Path('claims/runs/c/run.json').read_text()\n",
        scripts / "daily" / "reader.py": "from pathlib import Path\np = Path('daily/DP-001/run.json').read_text()\n",
        scripts / "forklift" / "reader.py": "from pathlib import Path\np = Path('FO-001/run.json').read_text()\n",
        scripts / "engine" / "prog" / "boom_migrate.py":
            "from pathlib import Path\np = Path('program.json').read_text()\n",
    }
    for path, content in exclusions.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for function in checks:
        assert invoke(function, planted) == [], function.__name__
