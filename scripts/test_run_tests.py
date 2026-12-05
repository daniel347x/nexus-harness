"""Isolated launcher selection, dependency warnings, setup and cleanup checks."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import pytest


NEXUS_PYTHON = "/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python"
MODULES = {
    "pytest", "fastmcp", "mcp.shared.exceptions", "yaml", "jsonschema", "highspy", "numpy",
    "ortools.linear_solver.pywraplp", "xdist",
}


def fake_python(path, *, missing=(), exit_code=0, parallel_exit=None):
    """Execute the real probe against fake imports; record setup and pytest calls. A pytest call with `-n` (the
    parallel pass) exits with parallel_exit when given, every other pytest call with exit_code."""
    parallel_exit = exit_code if parallel_exit is None else parallel_exit
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""
        import importlib
        import json
        import os
        from pathlib import Path
        import sys
        import types

        available = {sorted(MODULES - set(missing))!r}
        args = sys.argv[1:]
        if args == ["-"]:
            def load(name):
                if name not in available:
                    raise ImportError(name)
                return types.ModuleType(name)
            importlib.import_module = load
            exec(compile(sys.stdin.read(), "<dependency probe>", "exec"))
        else:
            with open(os.environ["LAUNCHER_CALLS"], "a") as output:
                output.write(json.dumps({{"python": sys.argv[0], "args": args}}) + "\\n")
            if args[:2] == ["-m", "venv"]:
                target = Path(args[-1]) / "bin" / "python"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(Path(__file__).read_text())
                target.chmod(0o755)
            elif args[:2] == ["-m", "pytest"]:
                print(json.dumps({{"python": sys.argv[0], "args": args,
                                  "cwd": os.getcwd(), "tmp": os.environ["TMPDIR"],
                                  "tmp_exists": Path(os.environ["TMPDIR"]).is_dir(),
                                  "bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),
                                  "pythonpath": os.environ.get("PYTHONPATH"),
                                  "agy_scripts": os.environ.get("AGY_SCRIPTS")}}))
                sys.exit({parallel_exit} if "-n" in args else {exit_code})
    """))
    path.chmod(0o755)
    return path


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    # Replace only the fixed NEXUS candidate in a private copy, never a live venv.
    launcher = tmp_path / "scripts" / "run_tests.sh"
    launcher.parent.mkdir()
    nexus = tmp_path / "nexus" / "python"
    source = Path(__file__).with_name("run_tests.sh").read_text()
    launcher.write_text(source.replace(NEXUS_PYTHON, str(nexus)))
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("LAUNCHER_CALLS", str(tmp_path / "calls.jsonl"))
    monkeypatch.delenv("OC_PY", raising=False)
    return {
        "launcher": launcher, "nexus": nexus, "system": bin_dir / "python3",
        "dedicated": home / ".local/share/opencode-companion/test-venv/bin/python",
        "cwd": tmp_path, "calls": tmp_path / "calls.jsonl",
    }


def invoke(sandbox, *args):
    return subprocess.run(
        ["bash", str(sandbox["launcher"]), *args], cwd=sandbox["cwd"],
        capture_output=True, text=True, timeout=20,
    )


def calls(sandbox):
    return [json.loads(line) for line in sandbox["calls"].read_text().splitlines()]


def test_prefers_complete_test_venv_and_preserves_arguments_and_cleanup(sandbox):
    fake_python(sandbox["dedicated"])
    fake_python(sandbox["nexus"])
    fake_python(sandbox["system"])
    result = invoke(sandbox, "tests/a file.py::test_example", "-rs")
    assert result.returncode == 0 and result.stderr == ""
    receipt = json.loads(result.stdout)
    assert receipt["python"] == str(sandbox["dedicated"])
    assert receipt["args"][:6] == ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]
    assert receipt["args"][-2:] == ["tests/a file.py::test_example", "-rs"]
    assert receipt["cwd"] == str(sandbox["cwd"])
    assert receipt["bytecode"] == "1" and receipt["tmp_exists"]
    root = Path(receipt["tmp"]).parent
    assert root.parent == Path("/tmp/opencode")
    assert f"--basetemp={root}/pytest" in receipt["args"]
    assert not root.exists()


def test_explicit_python_wins_even_when_incomplete_and_keeps_pytest_exit(sandbox, monkeypatch):
    fake_python(sandbox["dedicated"])
    override = fake_python(
        sandbox["cwd"] / "override python", missing={"highspy", "numpy"}, exit_code=7)
    monkeypatch.setenv("OC_PY", str(override))
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 7
    assert json.loads(result.stdout)["python"] == str(override)
    assert len(result.stderr.splitlines()) == 1
    assert "highspy numpy" in result.stderr and "--setup" in result.stderr
    assert "skip or fail" in result.stderr
    assert not Path(json.loads(result.stdout)["tmp"]).parent.exists()


def test_complete_explicit_python_is_quiet(sandbox, monkeypatch):
    override = fake_python(sandbox["cwd"] / "override")
    monkeypatch.setenv("OC_PY", str(override))
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 0 and result.stderr == ""
    assert json.loads(result.stdout)["python"] == str(override)


def test_falls_back_to_complete_nexus_instead_of_incomplete_test_venv(sandbox):
    fake_python(sandbox["dedicated"], missing={"highspy"})
    fake_python(sandbox["nexus"])
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 0 and result.stderr == ""
    assert json.loads(result.stdout)["python"] == str(sandbox["nexus"])


def test_system_python_remains_a_complete_fallback(sandbox):
    fake_python(sandbox["system"])
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 0 and result.stderr == ""
    assert json.loads(result.stdout)["python"] == str(sandbox["system"])


def test_no_complete_python_warns_about_every_missing_package_and_still_runs(sandbox):
    fake_python(sandbox["nexus"], missing={
        "jsonschema", "highspy", "numpy", "ortools.linear_solver.pywraplp"})
    fake_python(sandbox["system"], missing=MODULES - {"pytest"})
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 0
    assert json.loads(result.stdout)["python"] == str(sandbox["nexus"])
    assert len(result.stderr.splitlines()) == 1
    assert "jsonschema highspy numpy ortools" in result.stderr
    assert str(sandbox["launcher"]) in result.stderr and "--setup" in result.stderr


def test_fallback_needs_pytest_not_a_particular_sdk(sandbox):
    fake_python(sandbox["dedicated"], missing={"pytest"})
    fake_python(sandbox["nexus"], missing={"fastmcp", "mcp.shared.exceptions", "yaml"})
    fake_python(sandbox["system"], missing=MODULES)
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 0
    assert json.loads(result.stdout)["python"] == str(sandbox["nexus"])
    assert "fastmcp mcp yaml" in result.stderr


def test_no_pytest_names_the_setup_command(sandbox):
    fake_python(sandbox["system"], missing={"pytest"})
    result = invoke(sandbox, "test_example.py")
    assert result.returncode == 3 and result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert "pytest" in result.stderr and "--setup" in result.stderr


@pytest.mark.parametrize("explicit", [False, True])
def test_setup_installs_requirements_only_in_the_dedicated_venv(sandbox, monkeypatch, explicit):
    creator = fake_python(sandbox["system"])
    if explicit:
        creator = fake_python(sandbox["cwd"] / "override")
        monkeypatch.setenv("OC_PY", str(creator))
    result = invoke(sandbox, "--setup")
    assert result.returncode == 0
    # Built in a temporary folder beside the target, then renamed into place (never half-built in place).
    venv = sandbox["dedicated"].parent.parent
    made = calls(sandbox)
    build = Path(made[0]["args"][-1])
    assert build.parent == venv.parent and build.name.startswith("test-venv.build.")
    assert made == [
        {"python": str(creator) if explicit else str(sandbox["system"]),
         "args": ["-m", "venv", "--system-site-packages", str(build)]},
        {"python": str(build / "bin" / "python"),
         "args": ["-m", "pip", "install", "-r",
                  str(sandbox["launcher"].with_name("requirements-test.txt"))]},
    ]
    assert sandbox["dedicated"].exists() and not build.exists()
    assert sorted(p.name for p in venv.parent.iterdir()) == ["test-venv"]
    assert not sandbox["nexus"].exists()


def pytest_calls(sandbox):
    return [call["args"] for call in calls(sandbox) if call["args"][:2] == ["-m", "pytest"]]


def test_parallel_runs_the_parallel_pass_then_the_exclusive_group_alone(sandbox):
    fake_python(sandbox["dedicated"])
    result = invoke(sandbox, "--parallel", "4", "tests/a file.py", "-rfE")
    assert result.returncode == 0
    first, second = pytest_calls(sandbox)
    root = Path(json.loads(result.stdout.splitlines()[0])["tmp"]).parent
    assert first == ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", f"--basetemp={root}/pytest",
                     "-n", "4", "--dist", "worksteal", "-m", "not exclusive", "tests/a file.py", "-rfE"]
    assert second == ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", f"--basetemp={root}/pytest-exclusive",
                      "-m", "exclusive", "tests/a file.py", "-rfE"]
    assert "--parallel" not in first + second and not root.exists()
    assert re.search(r"parallel pass exit 0 \(\d+ s\) · exclusive pass exit 0 \(\d+ s\) · exit 0$",
                     result.stderr.splitlines()[-1])


def test_parallel_narrows_both_passes_by_the_callers_mark_expression(sandbox):
    fake_python(sandbox["dedicated"])
    assert invoke(sandbox, "--parallel=3", "-m", "not slow", "x.py").returncode == 0
    assert invoke(sandbox, "--parallel=3", "-mfast", "x.py").returncode == 0
    marks = [args[args.index("-m", 2) + 1] for args in pytest_calls(sandbox)]
    assert marks == ["(not slow) and not exclusive", "(not slow) and exclusive",
                     "(fast) and not exclusive", "(fast) and exclusive"]
    assert all(args.count("-m") == 2 and args[-1] == "x.py" for args in pytest_calls(sandbox))


@pytest.mark.parametrize("first, second, code", [
    (0, 0, 0), (1, 0, 1), (0, 1, 1), (2, 1, 2), (5, 0, 0), (0, 5, 0), (5, 1, 1), (5, 5, 5)])
def test_parallel_exit_is_the_first_failing_pass_and_five_only_when_neither_collected(sandbox, first, second, code):
    fake_python(sandbox["dedicated"], exit_code=second, parallel_exit=first)
    result = invoke(sandbox, "--parallel", "2", "x.py")
    assert result.returncode == code and len(pytest_calls(sandbox)) == 2
    assert f"parallel pass exit {first} (" in result.stderr and f"exclusive pass exit {second} (" in result.stderr


@pytest.mark.parametrize("args", [
    ["x.py", "--parallel"], ["--parallel=", "x.py"], ["--parallel", "1", "x.py"], ["--parallel", "four", "x.py"],
    ["--parallel", "4", "-n", "2", "x.py"], ["--parallel", "4", "--dist=load", "x.py"]])
def test_parallel_refuses_a_bad_count_or_its_own_xdist_options_before_pytest(sandbox, args):
    fake_python(sandbox["dedicated"])
    result = invoke(sandbox, *args)
    assert result.returncode == 2 and result.stdout == "" and "--parallel" in result.stderr
    assert not sandbox["calls"].exists()


def test_parallel_without_xdist_names_the_setup_command_and_runs_nothing(sandbox):
    fake_python(sandbox["dedicated"], missing={"xdist"})
    result = invoke(sandbox, "--parallel", "4", "x.py")
    assert result.returncode == 3 and result.stdout == ""
    assert "pytest-xdist" in result.stderr and "--setup" in result.stderr
    assert not sandbox["calls"].exists()


def test_serial_run_needs_no_xdist(sandbox):
    fake_python(sandbox["dedicated"], missing={"xdist"})
    result = invoke(sandbox, "x.py")
    assert result.returncode == 0 and result.stderr == ""
    assert len(pytest_calls(sandbox)) == 1 and "-n" not in pytest_calls(sandbox)[0]


def test_every_exclusive_entry_names_a_file_and_a_test_that_exist():
    """A renamed or deleted test must not drop silently out of --parallel's exclusive group (conftest.EXCLUSIVE)."""
    import ast
    import conftest
    here = Path(__file__).parent
    for entry, reason in conftest.EXCLUSIVE.items():
        file, _, function = entry.partition("::")
        path = here / file
        assert reason.strip() and path.is_file() and path.name.startswith("test_"), entry
        if function:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
            names = {node.name for node in tree.body if isinstance(node, kinds)}
            names |= {f"{cls.name}::{node.name}" for cls in tree.body if isinstance(cls, ast.ClassDef)
                      for node in cls.body if isinstance(node, kinds)}
            assert function in names, entry


def test_clears_inherited_pythonpath_and_agy_scripts_for_serial_and_parallel(sandbox, monkeypatch):
    fake_python(sandbox["dedicated"])
    foreign = str(sandbox["cwd"] / "foreign-primary" / "scripts")
    monkeypatch.setenv("PYTHONPATH", foreign)
    monkeypatch.setenv("AGY_SCRIPTS", foreign)
    serial = invoke(sandbox, "x.py")
    assert serial.returncode == 0
    receipt = json.loads(serial.stdout)
    assert receipt["pythonpath"] is None and receipt["agy_scripts"] is None
    parallel = invoke(sandbox, "--parallel", "2", "x.py")
    assert parallel.returncode == 0
    receipts = [json.loads(line) for line in parallel.stdout.splitlines()]
    assert len(receipts) == 2
    assert all(r["pythonpath"] is None and r["agy_scripts"] is None for r in receipts)


def test_inherited_host_paths_do_not_shadow_worktree_imports_and_local_env_still_works(tmp_path):
    """Inherited host PYTHONPATH/AGY_SCRIPTS must not shadow worktree imports (serial or xdist), while a test that
    sets them locally still sees its own values."""
    import importlib.util

    primary = tmp_path / "primary" / "scripts"
    worktree = tmp_path / "worktree" / "scripts"
    primary.mkdir(parents=True)
    worktree.mkdir(parents=True)
    (primary / "shadow_probe_mod.py").write_text('ORIGIN = "primary"\n', encoding="utf-8")
    (worktree / "shadow_probe_mod.py").write_text('ORIGIN = "worktree"\n', encoding="utf-8")
    test_file = worktree / "test_shadow_probe.py"
    test_file.write_text(textwrap.dedent("""\
        import os
        from pathlib import Path
        import subprocess
        import sys
        import shadow_probe_mod

        def test_imports_worktree_module_without_inherited_host_vars():
            assert shadow_probe_mod.ORIGIN == "worktree"
            assert Path(shadow_probe_mod.__file__).resolve().parent == Path(__file__).resolve().parent
            assert "PYTHONPATH" not in os.environ
            assert "AGY_SCRIPTS" not in os.environ

        def test_local_pythonpath_and_agy_scripts_are_preserved(tmp_path, monkeypatch):
            local_dir = tmp_path / "local_pkg"
            local_dir.mkdir()
            (local_dir / "local_only_mod.py").write_text('VALUE = "local"\\n', encoding="utf-8")
            monkeypatch.setenv("PYTHONPATH", str(local_dir))
            monkeypatch.setenv("AGY_SCRIPTS", str(local_dir))
            probe = subprocess.run(
                [sys.executable, "-c",
                 "import os, local_only_mod; print(local_only_mod.VALUE, os.environ['AGY_SCRIPTS'])"],
                capture_output=True, text=True, check=True,
            )
            assert probe.stdout.strip() == f"local {local_dir}"
    """), encoding="utf-8")

    runner = Path(__file__).with_name("run_tests.sh")
    env = dict(os.environ, OC_PY=sys.executable, PYTHONPATH=str(primary), AGY_SCRIPTS=str(primary))
    serial = subprocess.run(
        ["bash", str(runner), str(test_file)], cwd=worktree.parent, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert serial.returncode == 0, f"serial failed:\n{serial.stdout}\n{serial.stderr}"
    if importlib.util.find_spec("xdist") is not None:
        parallel = subprocess.run(
            ["bash", str(runner), "--parallel", "2", str(test_file)], cwd=worktree.parent, env=env,
            capture_output=True, text=True, timeout=60,
        )
        assert parallel.returncode == 0, f"parallel failed:\n{parallel.stdout}\n{parallel.stderr}"
