#!/usr/bin/env python3
"""Offline tests for `oc_map_refresh.py`: C11.1 ranges, the cheap summary poll and the persistent probe.

What is pinned, all through a fake MCP client that records every call (no network, no daemon, no real waiting):

  * every LOOP poll — `system.job.status` carrying `job_id` — asks for `view: "summary"`, and nothing ever asks for
    the detail view inside the loop;
  * terminal detection and the warning print are unchanged: `completed` / `completed_with_warnings` return 0 and
    print top-level `warnings[:10]`; `failed` / `cancelled` return 4 with the error text and those warnings; a job
    still running at `--timeout` returns 5;
  * the dead `result_summary.warnings` read is gone: only top-level `warnings` reach the output;
  * `progress.*` and `result_summary.files_refreshed` are still printed;
  * exactly one launch per explicit targeted run, and the adopt step's job LIST call carries no `view`;
  * repository-root calls plan mark to main from joined snapshot paths, use up to three FILE jobs or one FOLDER,
    wait on cooldown and re-read the mark, publish success atomically, and do no daemon work for empty ranges;
  * an older daemon's `forbidden_parameter` refusal whose message names `view` logs ONE fallback line and every
    poll after it omits `view`; any other error — a different code, or `forbidden_parameter` for a different
    parameter — never triggers the fallback;
  * folder mode keeps ONE probe file per folder, `zz_oc_map_refresh_probe.py`: every run rewrites it with a sentinel
    function that did not exist before, waits on that name, and never deletes the file (so no ghost FILE node and no
    `file_missing` from beacon.check); its name lands once in git's local `info/exclude` (the shared one for a linked
    worktree); a refused launch puts the probe back exactly as it was; file mode never writes one.

"Before" (RED) evidence — the base poller, which never sends `view` and still reads `result_summary.warnings`:

    OC_MAP_REFRESH_CLIENT=/mnt/c/tmp/mci-068-jr4/base-poller.py python3 -m pytest scripts/test_oc_map_refresh.py -q

Without the variable the same file tests the real `scripts/oc_map_refresh.py`. `oc_common` always comes from the
real `scripts/` directory (the base copy lives outside the repository and has none beside it).
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_workflowy_invocation import adapter, Peer, serving  # noqa: F401 — parametrized real adapters

SCRIPTS = Path(__file__).resolve().parent
DEFAULT_CLIENT = SCRIPTS / "oc_map_refresh.py"

NODE = "abcd1234-aaaa-bbbb-cccc-dddddddddddd"
LAUNCH_JOB = "carto-refresh-folder-0123abcd"
ADOPTED_JOB = "carto-refresh-folder-fedc9876"
SENTINEL = "oc_test_sentinel"

_NOTE_TEXT = json.dumps({"success": True, "name": "test node", "note": "Path: scripts"})
_GOOD_LAUNCH = {"success": True, "job_id": LAUNCH_JOB, "status": "running"}
_RESOLVED = {"success": True, "match_count": 1}
_FORBIDDEN_VIEW = {
    "success": False,
    "error": {
        "code": "forbidden_parameter",
        "message": "forbidden parameter 'view'; allowed parameters: ['job_id']",
        "extra": {"parameters": ["view"]},
    },
}
_ADOPT_REPLY = {
    "detached_jobs": [
        {
            "job_id": ADOPTED_JOB,
            "root_uuid": NODE,
            # a real timestamp is far ahead of the fake clock's epoch, so the "created after we launched" filter passes
            "created_at": "2026-10-27T12:00:00Z",
        }
    ],
    "in_memory_jobs": [],
}

# The fallback is ONE line, and its wording is the implementer's (the contract names the behaviour, not the sentence):
# match any line that reports the summary view being unavailable, so a wording change does not churn the test. A plain
# error log that merely mentions a parameter name does not match: the line has to pair view/summary with a problem.
_ISSUE = r"(?:unavailable|not\s+available|unsupported|not\s+supported|rejected|refused|forbidden|ignored|dropped)"
_FALLBACK_RE = re.compile(
    r"older daemon"
    r"|without\s+(?:a\s+|the\s+)?view"
    r"|fallback"
    rf"|\b(?:view|summary)\b.{{0,40}}{_ISSUE}"
    rf"|{_ISSUE}.{{0,40}}\b(?:view|summary)\b",
    re.IGNORECASE,
)

_KNOWN_CALLS = {("node", "read"), ("beacon", "map.refresh"), ("system", "job.status"), ("beacon", "resolve")}


# ----------------------------------------------------------------------------------------------- the module under test


def _client_path() -> Path:
    """The poller to test: `OC_MAP_REFRESH_CLIENT` (an absolute path, for the base-copy RED run) or the real file."""
    raw = os.environ.get("OC_MAP_REFRESH_CLIENT")
    if not raw:
        return DEFAULT_CLIENT
    path = Path(raw).expanduser()
    if not path.is_file():
        pytest.fail(f"OC_MAP_REFRESH_CLIENT={raw!r} is not a file — the RED harness would be testing nothing")
    return path


def _load_client(path: Path):
    """Import `oc_map_refresh.py` (or its base copy) by path, with the real `scripts/` on `sys.path` for `oc_common`."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    name = "oc_map_refresh_under_test_" + re.sub(r"\W+", "_", path.stem)
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def client():
    return _load_client(_client_path())


# --------------------------------------------------------------------------------------------- the fakes (no network)


class _FakeClock:
    """A deterministic clock: `monotonic()` never moves on its own, and a fake sleep advances it by its delay."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 1_700_000_000.0 + (self.now - 1_000.0)

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeAsyncio:
    """`asyncio` with only `sleep` replaced: no poller wait is ever real; everything else is the real module."""

    def __init__(self, sleep) -> None:
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(asyncio, name)


class _FakeTime:
    """`time` on the fake clock; the rest of the module is the real one."""

    def __init__(self, clock: _FakeClock) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def time(self) -> float:
        return self._clock.time()

    def __getattr__(self, name):
        return getattr(time, name)


class _FakeWorkflowy:
    """The Workflowy client the poller's `async with Workflowy() as wf:` gets: scripted replies, every call recorded.

    Each recorded params dict is a COPY taken at call time, so a poller that reuses (and mutates) one params dict is
    still seen sending `view` on the calls that carried it.
    """

    def __init__(self, *, launch=None, polls=None, adopt=None, resolve=None, note_text=_NOTE_TEXT) -> None:
        self.launch = _GOOD_LAUNCH if launch is None else launch
        self.polls = list(polls or [])
        self.adopt = _ADOPT_REPLY if adopt is None else adopt
        self.resolve = list(resolve or [_RESOLVED])
        self.note_text = note_text
        self.calls: list[tuple[str, str, dict]] = []
        self._poll_i = 0
        self._resolve_i = 0

    async def __aenter__(self) -> "_FakeWorkflowy":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def read_note_text(self, handle: str) -> str:
        self.calls.append(("node", "read", {"node_handle": handle}))
        return self.note_text

    async def call(self, family: str, verb: str, params: dict | None = None, *, invocation_id=None) -> str:
        if invocation_id is not None:
            from workflowy_invocation import validate_invocation_id
            validate_invocation_id(invocation_id)
        p = dict(params or {})
        self.calls.append((family, verb, p))
        if (family, verb) == ("beacon", "map.refresh"):
            return json.dumps(self.launch)
        if (family, verb) == ("beacon", "resolve"):
            reply = self.resolve[min(self._resolve_i, len(self.resolve) - 1)]
            self._resolve_i += 1
            return json.dumps(reply)
        if (family, verb) == ("system", "job.status") and "job_id" in p:
            reply = self.polls[min(self._poll_i, len(self.polls) - 1)]
            self._poll_i += 1
            return json.dumps(reply)
        if (family, verb) == ("system", "job.status"):
            return json.dumps(self.adopt)
        return json.dumps({"success": False, "error": {"code": "unexpected_call", "message": f"{family}.{verb}"}})


# --------------------------------------------------------------------------------------------- scripted job records


def _running(done: int, total: int, phase: str = "files") -> dict:
    return {
        "status": "running",
        "progress": {"completed_files": done, "total_files": total, "current_phase": phase},
    }


def _completed(files_refreshed, warnings=None, summary_warnings=None) -> dict:
    summary: dict = {"files_refreshed": files_refreshed}
    if summary_warnings is not None:
        summary["warnings"] = summary_warnings
    rec: dict = {"status": "completed", "result_summary": summary}
    if warnings is not None:
        rec["warnings"] = warnings
    return rec


# --------------------------------------------------------------------------------------------- running and inspecting


def _run(mod, monkeypatch, capsys, *, polls, launch=None, adopt=None, resolve=None, timeout=600, poll=15,
         mode="file", expect_symbol=SENTINEL, repo_path=None, manager=None) -> tuple[int, str, str, list]:
    wf = _FakeWorkflowy(launch=launch, polls=polls, adopt=adopt, resolve=resolve)
    clock = _FakeClock()

    async def fake_sleep(delay):
        clock.advance(delay)

    monkeypatch.setattr(mod, "Workflowy", lambda *a, **k: wf)
    monkeypatch.setattr(mod, "asyncio", _FakeAsyncio(fake_sleep))
    monkeypatch.setattr(mod, "time", _FakeTime(clock))

    args = argparse.Namespace(
        node=NODE,
        mode=mode,
        repo_path=repo_path,
        no_probe=False,
        expect_symbol=expect_symbol,
        timeout=timeout,
        poll=poll,
        dry_run=False,
    )
    if manager is None:
        code = asyncio.run(mod.main(args))
    else:
        import oc_doorbell
        monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *_: (object() if manager else None, None))
        code = asyncio.run(mod.cli(args))
    captured = capsys.readouterr()
    unknown = [(f, v) for f, v, _ in wf.calls if (f, v) not in _KNOWN_CALLS]
    assert not unknown, f"the poller made calls this test does not script: {unknown}"
    return code, captured.out, captured.err, wf.calls


def _loop_polls(calls) -> list[dict]:
    """The loop's polls: `system.job.status` calls that name one job (the adopt step's list call names none)."""
    return [p for f, v, p in calls if (f, v) == ("system", "job.status") and "job_id" in p]


def _launches(calls) -> list[dict]:
    return [p for f, v, p in calls if (f, v) == ("beacon", "map.refresh")]


def _job_list_calls(calls) -> list[dict]:
    return [p for f, v, p in calls if (f, v) == ("system", "job.status") and "job_id" not in p]


def _fallback_lines(*texts: str) -> list[str]:
    return [ln for text in texts for ln in text.splitlines() if _FALLBACK_RE.search(ln)]


def _views(calls) -> set:
    return {p.get("view") for _, _, p in calls}


def _assert_summary_view_only(calls) -> None:
    assert "detail" not in _views(calls), f"the loop must never request the detail view: {_views(calls)}"
    polls = _loop_polls(calls)
    assert polls, "no loop poll was made"
    for p in polls:
        assert p.get("view") == "summary", f"loop poll without view='summary': {p}"
        assert p.get("job_id") == LAUNCH_JOB, f"loop poll for the wrong job: {p}"


def _assert_one_launch(calls) -> None:
    launches = _launches(calls)
    assert len(launches) == 1, f"expected exactly one launch, got {launches}"
    assert launches[0].get("node_handle") == NODE
    assert launches[0].get("mode") == "file"


# ----------------------------------------------------------------------------------------------------------- the tests


def test_loop_asks_for_the_summary_view_and_completed_exits_zero(client, monkeypatch, capsys, tmp_path):
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        polls=[_running(1, 4, "scan"), _running(2, 4, "files"), _completed(4)],
        repo_path=str(tmp_path),
    )
    assert code == 0, out + err
    polls = _loop_polls(calls)
    assert len(polls) == 3, "the loop must poll every --poll seconds until terminal"
    _assert_summary_view_only(calls)
    _assert_one_launch(calls)
    # progress and files_refreshed still reach the operator's line
    assert "1/4 files" in out and "2/4 files" in out
    assert "files_refreshed=4" in out
    assert "sentinel resolved yes" in out
    # file mode writes no probe and resolves the caller-supplied sentinel
    assert not list(tmp_path.glob("zz_oc_map_refresh_probe*")), "file mode must never write a probe"
    resolves = [p for f, v, p in calls if (f, v) == ("beacon", "resolve")]
    assert resolves and all(p.get("source_handle") == SENTINEL for p in resolves)


def test_completed_with_warnings_exits_zero_and_prints_top_level_warnings_only(client, monkeypatch, capsys):
    warnings = [f"w{i}" for i in range(12)]
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        polls=[_running(3, 3), _completed(3, warnings=warnings, summary_warnings=["dead-summary-warning"])],
    )
    assert code == 0, out + err
    _assert_summary_view_only(calls)
    printed = [ln for ln in out.splitlines() if ln.startswith("  warning: ")]
    assert printed == [f"  warning: w{i}" for i in range(10)], f"top-level warnings[:10] only, got {printed}"
    assert "dead-summary-warning" not in out + err, "result_summary.warnings is dead in the summary view and must be gone"


def test_summary_warnings_are_never_printed(client, monkeypatch, capsys):
    # A record whose warnings sit only under result_summary: the base poller printed them; the summary poller must not.
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        polls=[_running(1, 2), _completed(2, summary_warnings=["dead-summary-warning"])],
    )
    assert code == 0, out + err
    _assert_summary_view_only(calls)
    assert "dead-summary-warning" not in out + err
    assert "warning:" not in out + err


def test_failed_exits_four_with_error_text_and_top_level_warnings(client, monkeypatch, capsys):
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        polls=[
            _running(1, 2),
            {
                "status": "failed",
                "error": {"code": "map_target_invalid", "message": "target vanished"},
                "warnings": ["w-one", "w-two"],
            },
        ],
    )
    assert code == 4, out + err
    _assert_summary_view_only(calls)
    _assert_one_launch(calls)
    assert "FAILED" in err and "map_target_invalid: target vanished" in err
    assert "  warning: w-one" in err and "  warning: w-two" in err


def test_cancelled_exits_four(client, monkeypatch, capsys):
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[_running(1, 2), {"status": "cancelled"}])
    assert code == 4, out + err
    _assert_summary_view_only(calls)
    assert "cancelled" in err.lower()


def test_still_running_at_the_cap_exits_five(client, monkeypatch, capsys):
    code, out, err, calls = _run(
        client, monkeypatch, capsys, polls=[_running(1, 9)] * 5, timeout=10, poll=15
    )
    assert code == 5, out + err
    polls = _loop_polls(calls)
    assert not polls, "a poll sleep longer than the remaining cap must not begin a post-deadline status call"
    _assert_one_launch(calls)
    assert "still running detached" in err and "do NOT re-fire" in err
    assert LAUNCH_JOB in err


@pytest.mark.parametrize("manager,expected", [(True, 0), (False, 5)])
def test_confirmed_active_refresh_uses_the_shared_manager_notification_boundary(client, monkeypatch, capsys, manager, expected):
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[_running(1, 9)], timeout=10, poll=15, manager=manager)
    assert code == expected
    _assert_one_launch(calls)  # every launch is the fake client; no live refresh is ever run
    if manager:
        assert out.startswith(f"⏳ refresh still running: job {LAUNCH_JOB};")
        assert "never re-fire" in out and "failed" not in out and "failure" not in out and not err


def test_manager_refresh_with_unknown_state_or_failed_job_stays_non_zero(client, monkeypatch, capsys):
    launch = {"success": True, "job_id": LAUNCH_JOB, "status": "unknown"}
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[{"status": "unknown"}],
                                launch=launch, timeout=10, poll=15, manager=True)
    assert code == 5 and out.startswith("❓ UNKNOWN:")
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[{"status": "failed"}], manager=True)
    assert code == 4 and "FAILED" in out


def test_manager_refresh_transport_and_prelaunch_timeouts_remain_unknown(client, monkeypatch, capsys):
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[], timeout=0, manager=True)
    assert code == 5 and out.startswith("❓ UNKNOWN:") and not _launches(calls)
    original = _FakeWorkflowy.call

    async def gap(self, family, verb, params=None, **kwargs):
        if (family, verb) == ("system", "job.status") and (params or {}).get("job_id"):
            raise client.ObservationBudgetExpired("The status transport is unavailable.")
        return await original(self, family, verb, params, **kwargs)

    monkeypatch.setattr(_FakeWorkflowy, "call", gap)
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[], manager=True)
    assert code == 5 and out.startswith("❓ UNKNOWN:")
    _assert_one_launch(calls)


@pytest.mark.parametrize("code", [2, 3, 4, 5])
def test_manager_refresh_never_normalizes_usage_refusal_or_untyped_unknown_codes(client, monkeypatch, capsys, code):
    import oc_doorbell
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *_: (object(), None))

    async def stopped(args):
        return code
    monkeypatch.setattr(client, "main", stopped)
    assert asyncio.run(client.cli(argparse.Namespace(node=NODE))) == code


def test_older_daemon_falls_back_once_to_polls_without_a_view(client, monkeypatch, capsys):
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        polls=[_FORBIDDEN_VIEW, _running(1, 2), _completed(2)],
    )
    assert code == 0, out + err
    _assert_one_launch(calls)
    assert "detail" not in _views(calls)
    polls = _loop_polls(calls)
    assert polls[0].get("view") == "summary", "the first poll must ask for the summary view"
    assert all("view" not in p for p in polls[1:]), f"after the refusal no poll may carry view: {polls[1:]}"
    lines = _fallback_lines(out, err)
    assert len(lines) == 1, f"exactly one fallback line, got {lines}"
    # the run still reaches a terminal status and exits 0 — the fallback is not a failure
    assert "files_refreshed=2" in out


@pytest.mark.parametrize(
    "reply",
    [
        # a different error code is not a closed schema refusing `view`
        {"success": False, "error": {"code": "coherence_barrier_active", "message": "a barrier is active"}},
        # forbidden_parameter for a parameter that is not `view` (even if message names `view`)
        {
            "success": False,
            "error": {
                "code": "forbidden_parameter",
                "message": "forbidden parameter 'files'; allowed parameters: ['job_id', 'view']",
                "extra": {"parameters": ["files"]},
            },
        },
        # forbidden_parameter with prose mentioning `view` but no typed extra.parameters
        {
            "success": False,
            "error": {
                "code": "forbidden_parameter",
                "message": "forbidden parameter 'view'; allowed parameters: ['job_id']",
            },
        },
    ],
    ids=["other_error_code", "forbidden_parameter_other_name", "forbidden_parameter_prose_only"],
)
def test_non_view_errors_never_trigger_the_fallback(client, monkeypatch, capsys, reply):
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[reply, _running(1, 2), _completed(2)])
    assert code == 0, out + err
    _assert_one_launch(calls)
    _assert_summary_view_only(calls)  # every poll keeps view='summary'; the error is logged, not acted on
    assert _fallback_lines(out, err) == []


def test_an_unparsed_launch_adopts_the_active_job_and_never_launches_twice(client, monkeypatch, capsys):
    code, out, err, calls = _run(
        client,
        monkeypatch,
        capsys,
        launch={"success": True, "message": "job started"},
        polls=[_running(1, 2), _completed(2)],
    )
    assert code == 0, out + err
    _assert_one_launch(calls)  # the list is the authority, never a second launch
    lists = _job_list_calls(calls)
    assert lists, "an unparsed launch reply must fall through to the active-job list"
    assert "view" not in lists[0], "the adopt step's job LIST call is a list call: it carries no view"
    polls = _loop_polls(calls)
    assert polls and all(p.get("job_id") == ADOPTED_JOB for p in polls)
    assert all(p.get("view") == "summary" for p in polls)
    assert ADOPTED_JOB in out


# ------------------------------------------------------------------------------ the persistent probe (folder mode)

_REFUSED_LAUNCH = {"success": False, "error": {"code": "overlap_conflict", "message": "another job holds the region"}}
_NO_ACTIVE_JOBS = {"detached_jobs": [], "in_memory_jobs": []}


def _repo(tmp_path: Path) -> Path:
    """A disk folder with a plain `.git/info/`, as a refreshed repository root has."""
    (tmp_path / ".git" / "info").mkdir(parents=True)
    return tmp_path


def _sentinels(calls) -> set:
    return {p.get("source_handle") for f, v, p in calls if (f, v) == ("beacon", "resolve")}


def test_folder_mode_rewrites_one_persistent_probe_with_a_fresh_sentinel(client, monkeypatch, capsys, tmp_path):
    repo = _repo(tmp_path)
    probe = repo / client.PROBE_NAME
    seen = []
    for _ in range(2):
        code, out, err, calls = _run(client, monkeypatch, capsys, polls=[_completed(1)], mode="folder",
                                     expect_symbol=None, repo_path=str(repo))
        assert code == 0, out + err
        launches = _launches(calls)
        assert len(launches) == 1 and launches[0].get("mode") == "folder", launches
        (sentinel,) = _sentinels(calls)
        # the run waited on the probe's own function, and the probe outlives the run: its FILE node never goes missing
        assert probe.is_file(), "the probe must never be deleted"
        assert f"def {sentinel}()" in probe.read_text(encoding="utf-8")
        assert "sentinel resolved yes" in out
        seen.append(sentinel)
    assert seen[0] != seen[1], "every run needs a sentinel that did not exist before it"
    assert sorted(p.name for p in repo.iterdir() if p.name.startswith("zz_")) == [client.PROBE_NAME]
    excluded = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert excluded.count(client.PROBE_NAME) == 1, excluded


@pytest.mark.parametrize("before", [None, b"an earlier run's probe\n"], ids=["no_probe_yet", "probe_present"])
def test_a_refused_launch_puts_the_probe_back_as_it_was(client, monkeypatch, capsys, tmp_path, before):
    repo = _repo(tmp_path)
    probe = repo / client.PROBE_NAME
    if before is not None:
        probe.write_bytes(before)
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[_completed(1)], launch=_REFUSED_LAUNCH,
                                 adopt=_NO_ACTIVE_JOBS, mode="folder", expect_symbol=None, repo_path=str(repo))
    assert code == 3, out + err
    assert len(_launches(calls)) == 1 and not _loop_polls(calls)
    assert (probe.read_bytes() if probe.exists() else None) == before


def test_a_launched_job_keeps_the_new_probe_even_at_the_cap(client, monkeypatch, capsys, tmp_path):
    repo = _repo(tmp_path)
    probe = repo / client.PROBE_NAME
    probe.write_text("an earlier run's probe\n", encoding="utf-8")
    code, out, err, calls = _run(client, monkeypatch, capsys, polls=[_running(1, 9)] * 5, timeout=10,
                                 mode="folder", expect_symbol=None, repo_path=str(repo))
    assert code == 5, out + err
    assert "def oc_map_refresh_probe_" in probe.read_text(encoding="utf-8"), "the running job is mapping this probe"


def test_a_linked_worktree_excludes_the_probe_in_the_shared_git_dir(client, tmp_path):
    main, wt = tmp_path / "main", tmp_path / "wt"
    (main / ".git" / "info").mkdir(parents=True)
    gitdir = main / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (wt / "sub").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    assert client._git_info_dir(wt / "sub") == (main / ".git" / "info").resolve()
    assert client._exclude_probe_from_git(wt / "sub"), "the first run reports the line it added"
    assert client._exclude_probe_from_git(wt / "sub") == "", "a later run adds nothing"
    assert (main / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines().count(client.PROBE_NAME) == 1
    assert not (gitdir / "info").exists(), "git reads a worktree's exclude from the common dir, not its own gitdir"


@pytest.mark.parametrize('fault_on', [('beacon', 'map.refresh'), ('system', 'job.status')])
def test_restart_recovers_launch_or_poll_never_refires(client, adapter, monkeypatch, capsys, fault_on):
    peer = Peer('lost', fault_on=fault_on)
    def read(request):
        name, args = request['params']['name'], request['params']['arguments']
        if (name, args['verb']) == ('beacon', 'map.refresh'):
            return _GOOD_LAUNCH
        if (name, args['verb']) == ('system', 'job.status'):
            assert args['params']['job_id'] == LAUNCH_JOB
            return _completed(3)
        if (name, args['verb']) == ('beacon', 'resolve'):
            return _RESOLVED
        return json.loads(_NOTE_TEXT)
    peer.reader = read
    args = argparse.Namespace(node=NODE, mode='file', repo_path=None, no_probe=True, expect_symbol=SENTINEL,
                              timeout=600, poll=0, dry_run=False)
    with serving(peer) as url:
        monkeypatch.setattr(client, 'Workflowy', lambda: adapter(url))
        assert asyncio.run(client.main(args)) == 0
    out = capsys.readouterr().out
    launches = [r for r in peer.requests if r['params']['arguments']['verb'] == 'map.refresh']
    assert len([e for e in peer.effects if e[:2] == ('beacon', 'map.refresh')]) == 1
    key = launches[0]['params']['arguments']['params']['_nexus']['invocation_id']
    assert key in out and LAUNCH_JOB in out
    assert out.index(key) < out.index('launched ' + LAUNCH_JOB)
    if fault_on == ('beacon', 'map.refresh'):
        assert len(launches) == 2 and launches[1]['params']['arguments']['params']['_nexus']['intent'] == 'recover'
    else:
        assert len(launches) == 1


def test_unknown_launch_keeps_probe_and_never_adopts_or_refires(client, monkeypatch, capsys, tmp_path):
    from workflowy_invocation import OutcomeUnknown
    repo = _repo(tmp_path)
    wf = _FakeWorkflowy()
    original_call = wf.call
    async def unknown(family, verb, params=None, **kwargs):
        if verb == 'map.refresh':
            wf.calls.append((family, verb, dict(params)))
            raise OutcomeUnknown(kwargs['invocation_id'], 'receipt lost')
        return await original_call(family, verb, params, **kwargs)
    wf.call = unknown
    monkeypatch.setattr(client, 'Workflowy', lambda: wf)
    args = argparse.Namespace(node=NODE, mode='folder', repo_path=str(repo), no_probe=False, expect_symbol=None,
                              timeout=600, poll=0, dry_run=False)
    assert asyncio.run(client.main(args)) == 4
    assert len(_launches(wf.calls)) == 1 and not _job_list_calls(wf.calls)
    assert 'def oc_map_refresh_probe_' in (repo / client.PROBE_NAME).read_text()
    assert 'do NOT re-fire' in capsys.readouterr().err


# --------------------------------------------------------------------- P4 rev 2.6, C11.1: mark to main, entirely offline

LEFT = "11111111-aaaa-bbbb-cccc-dddddddddddd"
RIGHT = "22222222-aaaa-bbbb-cccc-dddddddddddd"
GUIDE = "33333333-aaaa-bbbb-cccc-dddddddddddd"
FOURTH = "44444444-aaaa-bbbb-cccc-dddddddddddd"


@pytest.fixture(autouse=True)
def _private_map_cache(tmp_path, monkeypatch):
    import oc_archive
    monkeypatch.setattr(oc_archive, "runtime_path", lambda: tmp_path / "absent-daemon")


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, timeout=15).stdout.strip()


@pytest.fixture()
def range_repo(tmp_path, monkeypatch):
    """A real scratch main and the daemon's manifest-named snapshot, never the live cache."""
    import oc_archive
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Map refresh fixture")
    _git(repo, "config", "user.email", "map-refresh@example.invalid")
    _git(repo, "config", "core.autocrlf", "false")
    contents = {
        ".nexusignore": "tests\ntest_*\n*.png\nscratch\n",
        "scripts/left/twin.py": "def left():\n    return 1\n",
        "scripts/right/twin.py": "def right():\n    return 1\n",
        "docs/guide.md": "# Guide\n",
        "scripts/fourth.py": "def fourth():\n    return 1\n",
        "tests/test_ignored.py": "# Not mapped\n",
    }
    for name, text in contents.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Initial map fixture")
    base = _git(repo, "rev-parse", "main")
    nodes = [
        {"id": NODE, "parent_id": None, "name": "[ap:MAPTEST] Source map", "note": f"Root: {repo}"},
        {"id": "scripts", "parent_id": NODE, "name": "scripts", "note": "Path: scripts"},
        {"id": "left", "parent_id": "scripts", "name": "left", "note": "Path: left"},
        {"id": "right", "parent_id": "scripts", "name": "right", "note": "Path: right"},
        {"id": LEFT, "parent_id": "left", "name": "twin.py", "note": "Path: twin.py"},
        {"id": RIGHT, "parent_id": "right", "name": "twin.py", "note": "Path: twin.py"},
        {"id": "docs", "parent_id": NODE, "name": "docs", "note": "Path: docs"},
        {"id": GUIDE, "parent_id": "docs", "name": "guide.md", "note": "Path: guide.md"},
        {"id": FOURTH, "parent_id": "scripts", "name": "fourth.py", "note": "Path: fourth.py"},
        # Neither another map's basename nor a folder is the requested FILE node.
        {"id": "other-map", "parent_id": None, "name": "Other map", "note": "Root: /elsewhere"},
        {"id": "other-twin", "parent_id": "other-map", "name": "twin.py", "note": "Path: twin.py"},
    ]
    runtime = tmp_path / "daemon"
    account = runtime / "cartographer_jobs" / ".coherence" / ("a" * 32)
    account.mkdir(parents=True)
    snapshot = account / "snapshot.json"
    snapshot.write_text(json.dumps({"epoch_number": 7, "nodes_export": {"nodes": nodes}}), encoding="utf-8")
    (account / "manifest.json").write_text(json.dumps({
        "epoch_number": 7, "base_snapshot_path": str(snapshot),
    }), encoding="utf-8")
    monkeypatch.setattr(oc_archive, "runtime_path", lambda: runtime)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mark = tmp_path / "state" / "opencode-companion" / "map-refresh" / (NODE + ".json")
    return argparse.Namespace(repo=repo, base=base, nodes=nodes, snapshot=snapshot, mark=mark)


def _commit_changes(fixture, *paths):
    for name in paths:
        path = fixture.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((path.read_text(encoding="utf-8") if path.exists() else "") + "# Changed\n", encoding="utf-8")
    _git(fixture.repo, "add", ".")
    _git(fixture.repo, "commit", "-m", "Change mapped files")
    return _git(fixture.repo, "rev-parse", "main")


def _seed_mark(fixture, *, through=None):
    fixture.mark.parent.mkdir(parents=True, exist_ok=True)
    fixture.mark.write_text(json.dumps({
        "at": "2026-12-07T00:00:00Z", "ok": True,
        "refreshed_through": through or fixture.base, "mode": "folder", "error": None,
    }), encoding="utf-8")


class _RangeWorkflowy(_FakeWorkflowy):
    def __init__(self, fixture, *, launches=None, polls=None, on_launch=None, on_poll=None):
        super().__init__(polls=polls or [_completed(1)], adopt=_NO_ACTIVE_JOBS,
                         note_text=f"Root: {fixture.repo}")
        self.launch_replies = list(launches or [_GOOD_LAUNCH])
        self.on_launch, self.on_poll = on_launch, on_poll
        self._launch_i = 0

    async def call(self, family, verb, params=None, **kwargs):
        if (family, verb) == ("beacon", "map.refresh"):
            self.calls.append((family, verb, dict(params)))
            if self.on_launch:
                self.on_launch(self._launch_i, params)
            reply = self.launch_replies[min(self._launch_i, len(self.launch_replies) - 1)]
            self._launch_i += 1
            return json.dumps(reply)
        if (family, verb) == ("system", "job.status") and "job_id" in (params or {}) and self.on_poll:
            self.on_poll(self._poll_i)
        return await super().call(family, verb, params, **kwargs)


def _run_range(client, fixture, monkeypatch, capsys, *, wf=None, on_sleep=None, dry_run=False, timeout=600, node=NODE):
    wf = wf or _RangeWorkflowy(fixture)
    clock, sleeps = _FakeClock(), []

    async def sleep(delay):
        sleeps.append(delay)
        if on_sleep:
            on_sleep(delay)
        clock.advance(delay)

    monkeypatch.setattr(client, "Workflowy", lambda: wf)
    monkeypatch.setattr(client, "time", _FakeTime(clock))
    monkeypatch.setattr(client, "asyncio", _FakeAsyncio(sleep))
    args = argparse.Namespace(node=node, mode="folder", repo_path=None, no_probe=False,
                              expect_symbol=None, timeout=timeout, poll=1, dry_run=dry_run)
    code = asyncio.run(client.main(args))
    output = capsys.readouterr()
    return code, output.out, output.err, wf.calls, sleeps


def _planned(client, fixture):
    return client.plan_range(fixture.repo, NODE, fixture.base, nodes=fixture.nodes)


@pytest.mark.parametrize("paths,expected", [
    (["scripts/left/twin.py"], [LEFT]),
    (["scripts/left/twin.py", "scripts/right/twin.py"], [LEFT, RIGHT]),
    (["scripts/left/twin.py", "scripts/right/twin.py", "docs/guide.md"], [GUIDE, LEFT, RIGHT]),
])
def test_c11_range_joins_path_segments_and_uses_file_nodes_through_three_files(client, range_repo, paths, expected):
    target = _commit_changes(range_repo, *paths)
    plan = _planned(client, range_repo)
    assert plan["through"] == target and plan["mode"] == "file"
    assert [item["node_handle"] for item in plan["targets"]] == expected
    assert all(item["mode"] == "file" for item in plan["targets"])


@pytest.mark.parametrize("change", ["four_files", "added", "removed", "renamed", "missing_node", "folder_not_file"])
def test_c11_structural_large_or_unmapped_ranges_take_one_folder(client, range_repo, change):
    if change == "four_files":
        _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py", "docs/guide.md", "scripts/fourth.py")
    elif change == "added":
        _commit_changes(range_repo, "scripts/new.py")
    elif change == "removed":
        _git(range_repo.repo, "rm", "scripts/left/twin.py")
        _git(range_repo.repo, "commit", "-m", "Remove mapped file")
    elif change == "renamed":
        _git(range_repo.repo, "mv", "scripts/left/twin.py", "scripts/left/renamed.py")
        _git(range_repo.repo, "commit", "-m", "Rename mapped file")
    else:
        _commit_changes(range_repo, "scripts/left/twin.py")
        if change == "missing_node":
            range_repo.nodes[:] = [row for row in range_repo.nodes if row["id"] != LEFT]
        else:
            # A joined Path for the directory cannot stand in for the changed file.
            row = next(row for row in range_repo.nodes if row["id"] == LEFT)
            row["note"] = "Path: ."
    plan = _planned(client, range_repo)
    assert plan["mode"] == "folder"
    assert plan["targets"] == [{"node_handle": NODE, "mode": "folder"}]


def test_c11_excluded_changes_do_not_refresh_or_hide_mapped_markdown(client, range_repo):
    _commit_changes(range_repo, "tests/test_ignored.py", "scratch/ignored.py")
    plan = _planned(client, range_repo)
    assert plan["mode"] == "none" and plan["targets"] == []
    _commit_changes(range_repo, "docs/guide.md")
    plan = _planned(client, range_repo)
    assert plan["mode"] == "file" and plan["targets"][0]["node_handle"] == GUIDE


def test_c11_two_file_jobs_advance_the_mark_only_after_both_succeed_and_wait_one_grace(
        client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    observed = []

    def before_terminal(index):
        observed.append(json.loads(range_repo.mark.read_text())["refreshed_through"])

    wf = _RangeWorkflowy(range_repo, on_poll=before_terminal)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 0, out + err
    assert _launches(calls) == [{"node_handle": LEFT, "mode": "file"}, {"node_handle": RIGHT, "mode": "file"}]
    assert observed == [range_repo.base, range_repo.base]
    assert sleeps.count(client.BLIND_GRACE_S) == 1
    assert not _sentinels(calls) and not (range_repo.repo / client.PROBE_NAME).exists()
    record = json.loads(range_repo.mark.read_text())
    assert set(record) == {"at", "ok", "refreshed_through", "mode", "error"}
    assert record["ok"] is True and record["error"] is None
    assert record["refreshed_through"] == target and record["mode"] == "file"
    assert record["at"].endswith("Z") and "folder_refreshes=0" in out


def test_c11_failed_later_file_never_advances_the_mark(client, range_repo, monkeypatch, capsys):
    _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    wf = _RangeWorkflowy(range_repo, polls=[_completed(1), {"status": "failed", "error": {
        "code": "test_failure", "message": "The second file failed",
    }}])
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 4, out + err
    assert len(_launches(calls)) == 2
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == range_repo.base
    assert client.BLIND_GRACE_S not in sleeps


@pytest.mark.parametrize("initial_mark", [False, True], ids=["first_call", "added_file"])
def test_c11_first_call_or_added_file_refreshes_one_folder_and_marks_launch_main(
        client, range_repo, monkeypatch, capsys, initial_mark):
    target = _commit_changes(range_repo, "scripts/new.py")
    if initial_mark:
        _seed_mark(range_repo)

    def move_main(index, params):
        if index == 0:
            _commit_changes(range_repo, "scripts/fourth.py")

    wf = _RangeWorkflowy(range_repo, on_launch=move_main)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 0, out + err
    assert _launches(calls) == [{"node_handle": NODE, "mode": "folder"}]
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == target
    assert "folder_refreshes=1" in out and _sentinels(calls)


def test_c11_cooldown_wait_rereads_mark_and_exits_zero_when_another_call_covered_it(
        client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    refused = {"success": False, "error": {
        "code": "cooldown_active", "message": "Cooling down", "detail": {"retry_after": 73},
    }}
    wf = _RangeWorkflowy(range_repo, launches=[refused])

    def another_call(delay):
        if delay == 73:
            _seed_mark(range_repo, through=target)

    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf, on_sleep=another_call)
    assert code == 0, out + err
    assert sleeps == [73] and len(_launches(calls)) == 1
    assert not _loop_polls(calls) and "already covered" in out.lower()
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == target


def test_c11_later_file_cooldown_waits_then_takes_one_folder(client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    refused = {"success": False, "error": {
        "code": "cooldown_active", "message": "Cooling down", "retry_after": 67,
    }}
    wf = _RangeWorkflowy(range_repo, launches=[_GOOD_LAUNCH, refused, _GOOD_LAUNCH])
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 0, out + err
    assert _launches(calls) == [
        {"node_handle": LEFT, "mode": "file"}, {"node_handle": RIGHT, "mode": "file"},
        {"node_handle": NODE, "mode": "folder"},
    ]
    assert 67 in sleeps and "folder_refreshes=1" in out
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == target


def test_c11_cooldown_without_coverage_replans_from_the_new_mark(client, range_repo, monkeypatch, capsys):
    middle = _commit_changes(range_repo, "scripts/left/twin.py")
    target = _commit_changes(range_repo, "scripts/right/twin.py")
    _seed_mark(range_repo)
    refused = {"success": False, "error": {
        "code": "cooldown_active", "message": "Cooling down", "retry_after": 61,
    }}
    wf = _RangeWorkflowy(range_repo, launches=[refused, _GOOD_LAUNCH])

    def another_call(delay):
        if delay == 61:
            _seed_mark(range_repo, through=middle)

    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf, on_sleep=another_call)
    assert code == 0, out + err
    assert _launches(calls) == [{"node_handle": LEFT, "mode": "file"}, {"node_handle": RIGHT, "mode": "file"}]
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == target


@pytest.mark.parametrize("handle", [NODE, NODE[:8], "[ap:MAPTEST]"])
def test_c11_mark_identity_uses_the_full_cached_root_uuid(client, range_repo, monkeypatch, capsys, handle):
    _seed_mark(range_repo)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, node=handle)
    assert code == 0, out + err
    assert not _launches(calls) and "already covered" in out.lower()
    assert sorted(path.name for path in range_repo.mark.parent.iterdir()) == [NODE + ".json"]


def test_c11_dry_run_reads_snapshot_but_writes_no_probe_or_mark(client, range_repo, monkeypatch, capsys):
    _commit_changes(range_repo, "scripts/left/twin.py")
    _seed_mark(range_repo)
    before = range_repo.mark.read_bytes()
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, dry_run=True)
    assert code == 0, out + err
    assert not _launches(calls) and not sleeps
    assert range_repo.mark.read_bytes() == before
    assert not (range_repo.repo / client.PROBE_NAME).exists()
    assert LEFT in out and "DRY RUN" in out


def test_c11_ignore_edit_is_a_folder_refresh_even_when_it_excludes_itself(client, range_repo, monkeypatch, capsys):
    ignore = range_repo.repo / ".nexusignore"
    ignore.write_text(ignore.read_text() + ".nexusignore\nscripts/left\n", encoding="utf-8")
    _git(range_repo.repo, "add", ".")
    _git(range_repo.repo, "commit", "-m", "Change mapping rules")
    target = _git(range_repo.repo, "rev-parse", "main")
    _seed_mark(range_repo)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys)
    assert code == 0, out + err
    assert _launches(calls) == [{"node_handle": NODE, "mode": "folder"}]
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == target


@pytest.mark.parametrize("initial_mark", [False, True])
def test_c11_failure_status_keeps_the_old_mark_or_null(client, range_repo, monkeypatch, capsys, initial_mark):
    _commit_changes(range_repo, "scripts/left/twin.py")
    if initial_mark:
        _seed_mark(range_repo)
    wf = _RangeWorkflowy(range_repo, polls=[{"status": "failed", "error": {
        "code": "fixture_failure", "message": "The refresh failed",
    }}])
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 4, out + err
    record = json.loads(range_repo.mark.read_text())
    assert record["ok"] is False and "fixture_failure" in record["error"]
    assert record["refreshed_through"] == (range_repo.base if initial_mark else None)
    assert record["at"].endswith("Z")


def test_c11_atomic_mark_publication_leaves_no_temporary_record(client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "scripts/left/twin.py")
    _seed_mark(range_repo)
    replace, published = client.os.replace, []

    def publish(source, destination):
        published.append((json.loads(range_repo.mark.read_text()), json.loads(Path(source).read_text())))
        assert Path(destination) == range_repo.mark
        replace(source, destination)

    monkeypatch.setattr(client.os, "replace", publish)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys)
    assert code == 0, out + err
    assert len(published) == 1
    assert published[0][0]["refreshed_through"] == range_repo.base
    assert published[0][1]["refreshed_through"] == target
    assert list(range_repo.mark.parent.iterdir()) == [range_repo.mark]


def test_c11_mark_never_regresses_when_another_call_covers_newer_main(client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "scripts/left/twin.py")
    _seed_mark(range_repo)
    newer = []

    def cover_newer(index):
        newer.append(_commit_changes(range_repo, "scripts/right/twin.py"))
        _seed_mark(range_repo, through=newer[-1])

    wf = _RangeWorkflowy(range_repo, on_poll=cover_newer)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 0, out + err
    assert newer and newer[0] != target
    assert _launches(calls) == [{"node_handle": LEFT, "mode": "file"}]
    assert json.loads(range_repo.mark.read_text())["refreshed_through"] == newer[0]


@pytest.mark.parametrize("cache_only", [False, True], ids=["later_job_running", "final_cache_grace"])
def test_c11_timeout_only_marks_a_completely_refreshed_range(
        client, range_repo, monkeypatch, capsys, cache_only):
    target = _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    polls = [_completed(1), _completed(1) if cache_only else _running(0, 1)]
    wf = _RangeWorkflowy(range_repo, polls=polls)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf, timeout=3)
    assert code == (0 if cache_only else 5), out + err
    record = json.loads(range_repo.mark.read_text())
    assert record["refreshed_through"] == (target if cache_only else range_repo.base)
    assert record["ok"] is cache_only
    assert len(_launches(calls)) == 2


def test_c11_unknown_range_launch_stops_without_another_job_or_mark_advance(
        client, range_repo, monkeypatch, capsys):
    _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    _seed_mark(range_repo)
    unknown = {"success": False, "error": {
        "code": "upstream_outcome_unknown", "outcome": "unknown", "message": "Receipt unavailable",
    }}
    wf = _RangeWorkflowy(range_repo, launches=[unknown])
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys, wf=wf)
    assert code == 4, out + err
    assert len(_launches(calls)) == 1 and not _job_list_calls(calls) and not sleeps
    record = json.loads(range_repo.mark.read_text())
    assert record["refreshed_through"] == range_repo.base and record["ok"] is False


def test_c11_excluded_only_range_succeeds_without_any_daemon_call(client, range_repo, monkeypatch, capsys):
    target = _commit_changes(range_repo, "tests/test_ignored.py", "scratch/ignored.py")
    _seed_mark(range_repo)
    code, out, err, calls, sleeps = _run_range(client, range_repo, monkeypatch, capsys)
    assert code == 0, out + err
    assert calls == [] and sleeps == []
    record = json.loads(range_repo.mark.read_text())
    assert record["refreshed_through"] == target and record["mode"] == "none" and record["ok"] is True
    assert not (range_repo.repo / client.PROBE_NAME).exists()


def test_c11_bursts_need_at_most_one_folder_and_current_calls_do_no_work(client, range_repo, monkeypatch, capsys):
    first = _run_range(client, range_repo, monkeypatch, capsys)
    same = _run_range(client, range_repo, monkeypatch, capsys)
    _commit_changes(range_repo, "scripts/new.py")
    _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    burst = _run_range(client, range_repo, monkeypatch, capsys)
    covered = _run_range(client, range_repo, monkeypatch, capsys)
    _commit_changes(range_repo, "scripts/left/twin.py", "scripts/right/twin.py")
    small = _run_range(client, range_repo, monkeypatch, capsys)
    assert all(result[0] == 0 for result in (first, same, burst, covered, small))
    assert _launches(first[3]) == [{"node_handle": NODE, "mode": "folder"}]
    assert _launches(burst[3]) == [{"node_handle": NODE, "mode": "folder"}]
    assert same[3] == covered[3] == []
    assert _launches(small[3]) == [{"node_handle": LEFT, "mode": "file"}, {"node_handle": RIGHT, "mode": "file"}]
    assert "folder_refreshes=1" in first[1] and "folder_refreshes=1" in burst[1]
    assert "folder_refreshes=0" in small[1]
