"""Immutable W6O-P1 acceptance tests: LOCKED [ap:TR6HPD] rev 5, Part B.

The fixtures execute checkout bytes in private trees, not a production launcher or
the real runtime store. Timeouts are test containment, not product latency limits.
Existing routing cases are preservation tests; missing mode and shared-prelude
behavior must be red at fa0fcedf717fa08b0027567ab4cc3edc8453a757.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest

import published_source as source
from test_published_source_fixture import build_published_source_harness


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
PRELUDE = SCRIPTS / "_published_source_prelude.sh"
SCRIPT_WRAPPERS = (
    "oc.sh", "oc_seat.sh", "oc_map_refresh.sh", "oc_measure.sh",
    "oc_upgrade.sh", "restart_oc_server.sh",
    "start_after_reboot.sh", "claude_host.sh", "claude_restart.sh",
    "claude_manager_headless.sh",
    "agy_version.sh", "claude_version.sh",
)
MISSING = object()


def manifest_at(root: Path, mode=MISSING) -> dict:
    """A schema-1 runtime manifest, including the exact legacy cohort without mode."""
    root.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": 1, "repository": "opencode-companion", "remote": "origin",
        "branch": "main", "commit": "a" * 40, "tree": "b" * 40,
        "root": str(root.resolve()), "checkout": str((root.parent / "checkout").resolve()),
    }
    if mode is not MISSING:
        data["mode"] = mode
    (root / ".published-source.json").write_text(json.dumps(data), encoding="utf-8")
    return data


def private_env(tmp_path: Path) -> dict:
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("WORKFLOWY_", "OPC_PRELUDE_", "OC_RECEIPT_"))
        and key not in ("PYTHONPATH", "AGY_SCRIPTS", "OC_PY", "OPC_TARGET_NEXUS_COMMIT")
    }
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), XDG_STATE_HOME=str(home / ".local/state"),
               PYTHONDONTWRITEBYTECODE="1")
    return env


def stage_shell(tmp_path: Path, relative: str, *, mode=MISSING, bound=False):
    """Copy the real shell seam; replace only its external handoff and interpreter."""
    root = tmp_path / "tree"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((ROOT / relative).read_bytes())
    if PRELUDE.exists():
        shutil.copyfile(PRELUDE, scripts / PRELUDE.name)
    shutil.copyfile(SCRIPTS / "published_source.py", scripts / "published_source.py")
    (scripts / "_oc_wsl_env.sh").write_text('export PY="$OC_PY"\n', encoding="utf-8")
    route = tmp_path / "route"
    py_args = tmp_path / "python-argv"
    # --read-mode is a helper call, not an exec handoff. Its optional path is
    # deliberately not prescribed here: the public contract names only the verb.
    (scripts / "source_entry.sh").write_text(
        "#!/bin/bash\n"
        'if [[ "${1:-}" == --read-mode ]]; then\n'
        '  if [[ -f "$TEST_MANIFEST" ]]; then\n'
        '    exec "$TEST_REAL_PY" -c \'import json,os; '
        'print(json.load(open(os.environ["TEST_MANIFEST"])).get("mode", "published"))\'\n'
        "  fi\n"
        "  printf '%s\\n' checkout_local; exit 0\n"
        "fi\n"
        'printf "%s\\0" "$@" > "$TEST_ROUTE"\n'
        "exit 73\n", encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_py = fake_bin / "python3"
    fake_py.write_text(
        '#!/bin/bash\nprintf "%s\\0" "$@" > "$TEST_PY_ARGS"\nexit 37\n',
        encoding="utf-8",
    )
    fake_py.chmod(0o755)
    env = private_env(tmp_path)
    env.update(PATH=f"{fake_bin}:/usr/bin:/bin", OC_PY=str(fake_py),
               TEST_ROUTE=str(route), TEST_PY_ARGS=str(py_args),
               TEST_REAL_PY=sys.executable, TEST_MANIFEST=str(root / ".published-source.json"))
    if bound:
        manifest_at(root, mode)
    return root, target, env, route, py_args


def nul_args(path: Path) -> list[str]:
    return path.read_bytes().decode().rstrip("\0").split("\0") if path.exists() else []


@pytest.mark.parametrize("mode", ["published", "checkout_local"])
def test_explicit_mode_round_trips_through_the_shared_manifest_reader(tmp_path, mode):
    root = tmp_path / "runtime" / "opencode-companion" / ("a" * 40)
    original = manifest_at(root, mode)
    identity = source.identity_from_file(root / "scripts" / "worker.py")
    assert isinstance(identity, dict)
    assert identity.get("mode") == mode
    assert all(identity[key] == value for key, value in original.items())
    validated = source._validate_manifest_dict(original, root)
    assert validated is not None and validated.get("mode") == mode


def test_pre_existing_schema_one_without_mode_normalizes_to_published(tmp_path):
    root = tmp_path / "runtime" / "opencode-companion" / ("a" * 40)
    old = manifest_at(root)
    before = (root / ".published-source.json").read_bytes()
    identity = source.identity_from_file(root / "scripts" / "oc_engine.py")
    assert isinstance(identity, dict) and identity.get("mode") == "published"
    assert all(identity[key] == value for key, value in old.items())
    assert (root / ".published-source.json").read_bytes() == before


def test_new_real_git_materialization_keeps_schema_one_and_writes_published_mode(tmp_path):
    harness = build_published_source_harness(tmp_path)
    store = source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    selected = store.materialize("opencode-companion", harness.initial_commit)
    written = json.loads((selected.root / source.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert source.SCHEMA_VERSION == written["schema"] == 1
    assert written.get("mode") == selected.to_dict().get("mode") == "published"
    assert source.identity_from_file(selected.root / "scripts/source_entry.sh") == selected.to_dict()


@pytest.mark.parametrize("damage", ["invalid mode", "corrupt JSON", "unknown schema"])
def test_invalid_manifest_fails_closed_instead_of_becoming_an_unbound_checkout(tmp_path, damage):
    root = tmp_path / "runtime" / "opencode-companion" / ("a" * 40)
    data = manifest_at(root, "published")
    if damage == "invalid mode":
        data["mode"] = "bogus"
    elif damage == "unknown schema":
        data["schema"] = 999
    text = "{this is corrupt JSON" if damage == "corrupt JSON" else json.dumps(data)
    (root / source.MANIFEST_NAME).write_text(text, encoding="utf-8")
    with pytest.raises(source.SourceError):
        source.identity_from_file(root / "scripts/oc_engine.py")


def test_manifest_validator_rejects_bogus_mode_with_source_error(tmp_path):
    root = tmp_path / "snapshot"
    data = manifest_at(root, "bogus")
    with pytest.raises(source.SourceError):
        source._validate_manifest_dict(data, root)


@pytest.mark.parametrize("name", SCRIPT_WRAPPERS)
def test_every_script_wrapper_sources_one_shared_prelude_with_declarative_inputs(name):
    text = (SCRIPTS / name).read_text(encoding="utf-8")
    sourced = re.search(r"(?m)^\s*(?:source|\.)\s+[^\n]*_published_source_prelude\.sh", text)
    assert sourced is not None, f"{name} still owns an inline published-source prelude"
    before = text[:sourced.start()]
    for variable in ("OPC_PRELUDE_SCRIPT", "OPC_PRELUDE_REFRESH", "OPC_PRELUDE_SKIP"):
        assert re.search(rf"\b{variable}=", before), f"{name} does not declare {variable} before sourcing"
    assert f"scripts/{name}" in before


@pytest.mark.parametrize("relative,args,refresh", [
    ("scripts/oc.sh", ["engine", "restart", "--json"], True),
    ("scripts/oc.sh", ["engine", "status", "--json"], False),
    ("scripts/oc.sh", ["restart", "--warm"], True),
    ("scripts/oc.sh", ["claude_restart", "--status"], False),
    ("scripts/oc.sh", ["claude_restart", "--recover", "operation-1"], False),
    ("scripts/oc.sh", ["tripwire", "install"], True),
    ("scripts/oc.sh", ["memory_cap", "--install"], True),
    ("scripts/claude_restart.sh", ["--warm"], True),
    ("scripts/claude_restart.sh", ["--status"], False),
    ("scripts/claude_restart.sh", ["--operations"], False),
    ("scripts/claude_restart.sh", ["--recover", "operation-1"], True),
    ("scripts/oc_upgrade.sh", ["--rollback"], True),
    ("scripts/restart_oc_server.sh", ["--warm"], True),
    ("scripts/restart_oc_server.sh", ["--after-stop", "--key", "k1"], False),
    *[(f"scripts/{name}", ["status"], False) for name in SCRIPT_WRAPPERS
      if name not in ("oc.sh", "claude_restart.sh", "oc_upgrade.sh", "restart_oc_server.sh")],
])
def test_unbound_wrapper_preserves_refresh_policy_and_exact_original_arguments(tmp_path, relative, args, refresh):
    _, target, env, route, _ = stage_shell(tmp_path, relative)
    done = subprocess.run(["bash", str(target), *args], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 73, (done.stdout, done.stderr)
    assert nul_args(route) == (["--refresh"] if refresh else []) + [relative, "--", *args]


@pytest.mark.parametrize("flag", ["--check", "-h", "--help"])
def test_restart_check_and_help_bypass_publication_and_only_reach_the_local_python(tmp_path, flag):
    _, target, env, route, py_args = stage_shell(tmp_path, "scripts/restart_oc_server.sh")
    done = subprocess.run(["bash", str(target), flag], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 37, (done.stdout, done.stderr)
    assert not route.exists()
    assert nul_args(py_args)[-1] == flag
    assert nul_args(py_args)[0].endswith("/scripts/opencode_server.py")


@pytest.mark.parametrize("flag", ["--check", "-h", "--help"])
def test_upgrade_check_and_help_do_not_request_publication_refresh(tmp_path, flag):
    _, target, env, route, _ = stage_shell(tmp_path, "scripts/oc_upgrade.sh")
    # Keep the real publication decision, then stop before the upgrade's
    # unrelated binary, Git and service probes. Both an in-place bypass and a
    # non-refreshing source handoff are valid existing read-only routes.
    text = target.read_text(encoding="utf-8")
    marker = 'BIN="$HOME/.opencode/bin/opencode"'
    assert marker in text
    target.write_text(text.split(marker, 1)[0] + "\nexit 37\n", encoding="utf-8")
    done = subprocess.run(["bash", str(target), flag], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode in (37, 73), (done.stdout, done.stderr)
    if route.exists():
        assert nul_args(route) == ["scripts/oc_upgrade.sh", "--", flag]


@pytest.mark.parametrize("mode", [MISSING, "published"], ids=["legacy schema one", "explicit published"])
def test_bound_oc_fast_path_starts_only_its_target_interpreter(tmp_path, mode):
    root, target, env, route, py_args = stage_shell(tmp_path, "scripts/oc.sh", mode=mode, bound=True)
    (root / "scripts/oc_receipt.py").write_text("# target placeholder\n", encoding="utf-8")
    done = subprocess.run(["bash", str(target), "receipt", "--help"], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 37, (done.stdout, done.stderr)
    assert not route.exists()
    assert nul_args(py_args) == [
        "-X", "utf8", str(root / "scripts/_oc_cli_run.py"), str(root / "scripts/oc_receipt.py"), "--help",
    ]


def test_checkout_local_manifest_does_not_masquerade_as_a_published_runtime(tmp_path):
    root, target, env, route, _ = stage_shell(
        tmp_path, "scripts/oc.sh", mode="checkout_local", bound=True)
    (root / "scripts/oc_receipt.py").write_text("# target placeholder\n", encoding="utf-8")
    done = subprocess.run(["bash", str(target), "receipt", "--help"], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 73, (done.stdout, done.stderr)
    assert nul_args(route) == ["scripts/oc.sh", "--", "receipt", "--help"]


def test_source_entry_exposes_the_single_mode_reader():
    assert "--read-mode" in (SCRIPTS / "source_entry.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("bound,mode,refresh,skip,expected", [
    (True, "published", 0, 0, 0),
    (True, MISSING, 0, 0, 0),
    (True, "checkout_local", 0, 0, 73),
    (True, "published", 1, 0, 73),
    (False, MISSING, 0, 1, 0),
], ids=["published in place", "legacy in place", "checkout rebind", "explicit refresh", "fast-path skip"])
def test_shared_prelude_executes_its_declared_mode_refresh_and_skip_contract(
    tmp_path, bound, mode, refresh, skip, expected,
):
    assert PRELUDE.is_file(), "the shared shell prelude has not been implemented"
    root, _, env, route, _ = stage_shell(tmp_path, "scripts/oc.sh", mode=mode, bound=bound)
    command = (
        f"OPC_PRELUDE_SCRIPT=scripts/oc.sh; OPC_PRELUDE_REFRESH={refresh}; OPC_PRELUDE_SKIP={skip}; "
        f"source {shlex.quote(str(root / 'scripts/_published_source_prelude.sh'))}; "
        "printf '%s\\n' 'continued in place'"
    )
    args = ["argument with spaces", "--json"]
    done = subprocess.run(["bash", "-c", command, "fixture", *args], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == expected, (done.stdout, done.stderr)
    if expected == 0:
        assert done.stdout == "continued in place\n" and not route.exists()
    else:
        assert nul_args(route) == (["--refresh"] if refresh else []) + ["scripts/oc.sh", "--", *args]


def test_vitals_published_commit_uses_the_shared_identity_reader(tmp_path, monkeypatch):
    import oc_vitals
    calls = []

    def identity(path):
        calls.append(Path(path))
        return {"commit": "c" * 40, "mode": "published"}

    monkeypatch.setattr(source, "identity_from_file", identity)
    if callable(getattr(oc_vitals, "identity_from_file", None)):
        monkeypatch.setattr(oc_vitals, "identity_from_file", identity)
    monkeypatch.setattr(oc_vitals, "HERE", tmp_path / "scripts")
    assert oc_vitals.published_commit() == "c" * 40
    assert calls, "published_commit bypassed published_source.identity_from_file"


@pytest.mark.parametrize("mode", [MISSING, "published", "checkout_local"],
                         ids=["legacy schema one", "published", "checkout local"])
def test_plugin_source_identity_shares_the_mode_contract(tmp_path, mode):
    node = shutil.which("node")
    if node is None:
        pytest.skip("The TypeScript boundary needs the project's Node runtime")
    root = tmp_path / "snapshot"
    manifest_at(root, mode)
    plugins = root / "plugins"
    plugins.mkdir()
    shutil.copyfile(ROOT / "plugins/source-context.ts", plugins / "source-context.ts")
    probe = root / "probe.mjs"
    probe.write_text(
        'import { sourceIdentity } from "./plugins/source-context.ts";\n'
        "console.log(JSON.stringify(sourceIdentity()));\n", encoding="utf-8")
    done = subprocess.run([node, "--experimental-strip-types", str(probe)],
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    identity = json.loads(done.stdout)
    assert identity.get("mode") == ("published" if mode is MISSING else mode)
    assert identity["schema"] == 1 and identity["commit"] == "a" * 40
