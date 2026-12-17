"""Dedicated regression tests for Unit 9 Category B1: oc_view_find.run_find I-3 session_identity contract.

Proves without monkeypatching engine.identity.session_identity that:
1. Seated `oc.sh view --find` / `--find-file` and `oc_view_find.run_find` use the attested `str`
   returned by `session_identity()` directly and persist `callerSession` + the literal question.
2. Unseated read-only CLI `--find` (`IdentityRefused("no_identity", ...)`) sets `callerSession = None`
   cleanly without crashing.
3. Conflicting multi-session identity (`IdentityRefused("several_identities", ...)`) still refuses
   loudly before writing any run record or launching a finder.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.identity import IdentityRefused, SESSION_ENV_VARS
import oc_view_find


SCRIPTS_DIR = Path(__file__).resolve().parent
LAUNCHER = SCRIPTS_DIR / "oc.sh"
WORDS = "Dan's $58 and $0.19 stay literal; `printf unexpected` stays text."


def _clear_session_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SESSION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _find_args(question: str = WORDS) -> SimpleNamespace:
    return SimpleNamespace(
        wait_on=None,
        find=question,
        since=None,
        find_agent=None,
        refresh=False,
    )


def _run_view_find_via_oc_sh(
    tmp_path: Path,
    form: str,
    *,
    session_env: dict[str, str],
    stdin: str = WORDS,
    expect_ok: bool = True,
) -> tuple[subprocess.CompletedProcess[str], list[Path]]:
    """Invoke the real Bash launcher `oc.sh view <form>` with an offline driver loading this worktree."""
    state_dir = tmp_path / "find-state"
    scratch_dir = tmp_path / "find-scratch"
    driver = tmp_path / "python-driver"
    driver.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import importlib
            import os
            import sys
            from pathlib import Path

            scripts_dir = Path({str(SCRIPTS_DIR)!r})
            sys.path.insert(0, str(scripts_dir))
            if sys.argv[1:3] != ["-X", "utf8"]:
                os.execv({sys.executable!r}, [{sys.executable!r}] + sys.argv[1:])

            script, arguments = sys.argv[3], sys.argv[4:]
            if Path(script).stem == "_oc_cli_run" and arguments:
                script, arguments = arguments[0], arguments[1:]

            cli = importlib.import_module(Path(script).stem)
            import oc_view_find as find

            assert Path(find.__file__).resolve() == (scripts_dir / "oc_view_find.py").resolve(), (
                f"expected worktree oc_view_find.py, got {{find.__file__}}"
            )
            find.STATE = Path({str(state_dir)!r})
            find.SCRATCH = Path({str(scratch_dir)!r})

            async def _offline_start(run, **kwargs):
                return find.save_run(
                    run,
                    state_dir=kwargs.get("state_dir"),
                    state="ready",
                    finishedAt=find.time.time(),
                    matches=[],
                    index={{"programs": 0}},
                    none="Offline fixture",
                )

            find.start_find = _offline_start
            sys.argv = [script] + arguments
            cli.main(arguments)
            """
        ),
        encoding="utf-8",
    )
    driver.chmod(0o700)

    env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV_VARS}
    env.update(
        {
            "OC_PY": str(driver),
            "PYTHONDONTWRITEBYTECODE": "1",
            "OC_TEST_ISOLATION": "1",
            "OC_ENGINE_DIR": str(tmp_path / "engine-isolated"),
            "OC_CLAUDE_HOST_SOCKET": str(tmp_path / "no-host.sock"),
        }
    )
    env.update(session_env)

    command = f"bash {shlex.quote(str(LAUNCHER))} view {form} <<'PROSE_EOF'\n{stdin}\nPROSE_EOF\n"
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    if expect_ok:
        assert result.returncode == 0, (result.stdout, result.stderr)
    else:
        assert result.returncode != 0, (result.stdout, result.stderr)
    runs_dir = state_dir / "runs"
    records = sorted(runs_dir.glob("find-*.json")) if runs_dir.is_dir() else []
    return result, records


@pytest.mark.parametrize("form", ["--find-file -", "--find -"])
def test_oc_sh_view_find_seated_saves_literal_question_and_caller_sid(tmp_path: Path, form: str) -> None:
    """Seated `oc.sh view --find` / `--find-file` succeeds and saves question + callerSession."""
    _result, records = _run_view_find_via_oc_sh(
        tmp_path,
        form,
        session_env={"OPENCODE_SESSION_ID": "ses_finder"},
        stdin=WORDS,
        expect_ok=True,
    )
    assert len(records) == 1
    saved = json.loads(records[0].read_text(encoding="utf-8"))
    assert saved["question"] == WORDS
    assert saved["callerSession"] == "ses_finder"


@pytest.mark.parametrize("form", ["--find-file -", "--find -"])
def test_oc_sh_view_find_unseated_sets_caller_session_none(tmp_path: Path, form: str) -> None:
    """Unseated read-only CLI `oc.sh view --find` / `--find-file` sets callerSession=None cleanly."""
    _result, records = _run_view_find_via_oc_sh(
        tmp_path,
        form,
        session_env={},
        stdin=WORDS,
        expect_ok=True,
    )
    assert len(records) == 1
    saved = json.loads(records[0].read_text(encoding="utf-8"))
    assert saved["question"] == WORDS
    assert saved["callerSession"] is None


def test_oc_sh_view_find_conflicting_identities_refuses_loudly(tmp_path: Path) -> None:
    """Conflicting multi-session env vars refuse loudly via oc.sh without writing a run record."""
    result, records = _run_view_find_via_oc_sh(
        tmp_path,
        "--find-file -",
        session_env={
            "OPENCODE_SESSION_ID": "ses_finder",
            "CC_CONTEXT_EXECUTION_ID": "cc-conflict",
        },
        stdin=WORDS,
        expect_ok=False,
    )
    assert "several_identities" in result.stderr
    assert records == []


@pytest.mark.parametrize(
    "env_name, raw_value, expected_sid",
    [
        ("OPENCODE_SESSION_ID", "ses_finder", "ses_finder"),
        ("OPENCODE_SESSION_ID", "  ses_finder  ", "ses_finder"),
        ("CC_CONTEXT_EXECUTION_ID", "cc-finder-42", "cc-finder-42"),
        ("AGY_CONTEXT_EXECUTION_ID", "agy-finder-99", "agy-finder-99"),
    ],
)
def test_run_find_seated_records_attested_str_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_name: str,
    raw_value: str,
    expected_sid: str,
) -> None:
    """run_find uses the str from engine.identity.session_identity() directly across all three I-3 vars."""
    _clear_session_env(monkeypatch)
    monkeypatch.setenv(env_name, raw_value)
    state_dir = tmp_path / "state"
    monkeypatch.setattr(oc_view_find, "SCRATCH", tmp_path / "scratch")

    seen_caller: list[object] = []

    async def fake_start(run, *, refresh=False, room=None, state_dir=None):
        del refresh, room
        seen_caller.append(run.get("callerSession"))
        return oc_view_find.save_run(
            run,
            state_dir=state_dir,
            state="ready",
            finishedAt=oc_view_find.time.time(),
            matches=[],
            index={"programs": 0},
            none="Offline fixture",
        )

    monkeypatch.setattr(oc_view_find, "start_find", fake_start)

    rc = oc_view_find.run_find(_find_args(WORDS), state_dir=state_dir)
    assert rc == 0
    assert seen_caller == [expected_sid]

    records = sorted((state_dir / "runs").glob("find-*.json"))
    assert len(records) == 1
    saved = json.loads(records[0].read_text(encoding="utf-8"))
    assert saved["question"] == WORDS
    assert saved["callerSession"] == expected_sid


@pytest.mark.parametrize(
    "blank_vars",
    [
        {},
        {"OPENCODE_SESSION_ID": "", "CC_CONTEXT_EXECUTION_ID": "   ", "AGY_CONTEXT_EXECUTION_ID": ""},
    ],
)
def test_run_find_unseated_no_identity_sets_caller_sid_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blank_vars: dict[str, str],
) -> None:
    """run_find maps IdentityRefused('no_identity') cleanly to callerSession=None."""
    _clear_session_env(monkeypatch)
    for name, value in blank_vars.items():
        monkeypatch.setenv(name, value)
    state_dir = tmp_path / "state"
    monkeypatch.setattr(oc_view_find, "SCRATCH", tmp_path / "scratch")

    seen_caller: list[object] = []

    async def fake_start(run, *, refresh=False, room=None, state_dir=None):
        del refresh, room
        seen_caller.append(run.get("callerSession"))
        return oc_view_find.save_run(
            run,
            state_dir=state_dir,
            state="ready",
            finishedAt=oc_view_find.time.time(),
            matches=[],
            index={"programs": 0},
            none="Offline fixture",
        )

    monkeypatch.setattr(oc_view_find, "start_find", fake_start)

    rc = oc_view_find.run_find(_find_args(WORDS), state_dir=state_dir)
    assert rc == 0
    assert seen_caller == [None]

    records = sorted((state_dir / "runs").glob("find-*.json"))
    assert len(records) == 1
    saved = json.loads(records[0].read_text(encoding="utf-8"))
    assert saved["question"] == WORDS
    assert saved["callerSession"] is None


@pytest.mark.parametrize(
    "pair",
    [
        {"OPENCODE_SESSION_ID": "ses_finder", "CC_CONTEXT_EXECUTION_ID": "cc-conflict"},
        {"OPENCODE_SESSION_ID": "ses_finder", "AGY_CONTEXT_EXECUTION_ID": "agy-conflict"},
        {"CC_CONTEXT_EXECUTION_ID": "cc-conflict", "AGY_CONTEXT_EXECUTION_ID": "agy-conflict"},
    ],
)
def test_run_find_conflicting_identities_raises_identity_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pair: dict[str, str],
) -> None:
    """Conflicting multi-session env vars raise IdentityRefused('several_identities') without saving."""
    _clear_session_env(monkeypatch)
    for name, value in pair.items():
        monkeypatch.setenv(name, value)
    state_dir = tmp_path / "state"
    monkeypatch.setattr(oc_view_find, "SCRATCH", tmp_path / "scratch")

    called = False

    async def fail_if_called(run, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("start_find must not be called when caller identity is conflicting")

    monkeypatch.setattr(oc_view_find, "start_find", fail_if_called)

    with pytest.raises(IdentityRefused) as exc_info:
        oc_view_find.run_find(_find_args(WORDS), state_dir=state_dir)
    assert exc_info.value.code == "several_identities"
    assert not called
    runs_dir = state_dir / "runs"
    assert not runs_dir.exists() or list(runs_dir.glob("find-*.json")) == []


def test_oc_view_find_uses_single_i3_identity_reader_only() -> None:
    """oc_view_find.py delegates caller identity strictly to engine.identity.session_identity."""
    src = (SCRIPTS_DIR / "oc_view_find.py").read_text(encoding="utf-8")
    for env_name in SESSION_ENV_VARS:
        assert env_name not in src, f"oc_view_find.py must not read {env_name} directly"
    assert "os.environ" not in src, "oc_view_find.py must not scan os.environ directly for identity"
