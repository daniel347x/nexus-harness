"""Isolated launcher selection, dependency warnings, setup and cleanup checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest


NEXUS_PYTHON = "/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python"
MODULES = {
    "pytest", "fastmcp", "mcp.shared.exceptions", "yaml", "jsonschema", "highspy", "numpy",
    "ortools.linear_solver.pywraplp",
}


def fake_python(path, *, missing=(), exit_code=0):
    """Execute the real probe against fake imports; record setup and pytest calls."""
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
                                  "bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE")}}))
                sys.exit({exit_code})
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
