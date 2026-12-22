#!/usr/bin/env python3
"""§9 dependency-contract checks for `oc_upgrade.sh --check`, with inert positive and altered-witness fixtures.

    PYTHONDONTWRITEBYTECODE=1 python -m pytest scripts/test_oc_upgrade_checks.py -q -p no:cacheprovider

Evidence classes:
  · scripts/fixtures/upgrade_source/candidate/ holds the contents of a candidate `packages/` directory: verbatim
    excerpts of upstream v2.2.6 (commit dc2ffcf8bf26f9e669b6aa22b95f50e12be15e06), exactly the regions the checker
    reads in every SOURCE locus the contract names (each excerpt's header line gives its upstream line range), plus a
    small projection of v2.0.24's protocol/openapi.json (the checked operations and component shapes are copied
    verbatim, while unchecked deep members and unused response codes are trimmed; the checked shapes hold in v2.2.6).
    `test_matches_the_installed_upstream_clone` runs the same checker against each real clone that is installed, so
    the full document is covered where it exists.
  · scripts/fixtures/upgrade_source/overlay-v2.3.0/ holds verbatim v2.3.0 excerpts (regen_upgrade_fixture.py --out
    --only) of the six loci 2.3.0 wrote another way (model-request, oauth, execution, step, restart, job); laid over
    the candidate fixture they prove the checker accepts both shapes, and their mutations fail the same groups.
  · The v2.3.2 consumer tests replace the three changed UP-12 and UP-14 regions in the older fixture with the
    corresponding upstream excerpts, so the new shapes and their mutations are tested without a local clone.
  · scripts/fixtures/upgrade_source/overlay-v2.4.5/ holds verbatim v2.4.5 excerpts of every locus the checker reads
    there (regen_upgrade_fixture.py --out, its manifest removed): 2.4.5 renamed the stream publisher, moved the
    request's headers and options under `http`/`native`, and rewrote Code Mode, the after hook, MCP recovery, the
    location list, resume and the shell handoff. Laid over the candidate fixture it passes; each mutation fails its group.
  · scripts/fixtures/upgrade_source/overlay-v2.5.1/ is the same for v2.5.1: a fork starts from the parent's instruction
    state at its copied history, the model's API is a view (`api.baseURL`, `internal(...)`), provider events carry
    `native`, the before hook's fields come from one hookEvent, Code Mode refuses a call during a planned handoff, a
    shared sign-in's credentials join the catalog, and a Code Mode notice may pass its own resume.
  · scripts/fixtures/upgrade_source/overlay-v2.6.6/ is the same for v2.6.6: replay converts the stored messages for
    baseTranscript, blobs leave the database handle, the hooks run in SessionModelRequest.provider, the HTTP transport
    prepares through route/send.ts, OpenAI gains an opt-in persistent reasoning, Code Mode passes its direct offers,
    OAuth's send adds same-origin headers, and the restart sweep silences a doorbell, passes the inbox to every recovery
    and writes resume and reattach over several lines.
  · No test fetches, installs, upgrades, restarts or launches anything. The bash tests use a throwaway HOME with a
    fake candidate clone and a git stub that logs and FAILS if it is called at all: a complete clone must need no
    acquisition, and a clone missing packages/ai/src must fail honestly instead of being checked partially.
  · The pre-existing checks read files the §9 fixture does not cover; the bash tests add the minimal witnesses in
    PREEXISTING_WITNESSES so the script's own wiring is exercised. Those witnesses do not stand in for the existing
    checks' own coverage.
  · UP-03/UP-04's client side is asserted inertly against `oc_client.oc_raw` (the one transport seam): request
    bodies, unwrapping and cursor paging for create/get/update/list/prompt/model/messages/status/inbox/delete. The
    paged active/inbox lifecycle fixture belongs to the seat tests and is not duplicated here.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "scripts" / "fixtures" / "upgrade_source" / "candidate"
OVERLAY_2_3 = REPO / "scripts" / "fixtures" / "upgrade_source" / "overlay-v2.3.0"
OVERLAY_2_4_5 = REPO / "scripts" / "fixtures" / "upgrade_source" / "overlay-v2.4.5"
OVERLAY_2_5_1 = REPO / "scripts" / "fixtures" / "upgrade_source" / "overlay-v2.5.1"
OVERLAY_2_6_6 = REPO / "scripts" / "fixtures" / "upgrade_source" / "overlay-v2.6.6"
CHECKER = REPO / "scripts" / "oc_upgrade_checks.py"
UPGRADE = REPO / "scripts" / "oc_upgrade.sh"
SHELL_FILES = ("core/src/shell.ts", "core/src/pty.ts", "core/src/tool/plugin/shell.ts")
REAL_UPSTREAMS = [Path(f"/home/daniel347x/diagnostics/opencode-src/opencode-v{v}/packages")
                  for v in ("2.2.6", "2.2.7", "2.3.0", "2.3.2", "2.4.2", "2.4.5", "2.4.6", "2.5.1", "2.6.6")]
LOCAL_FILES = ("proxy/oc_payload_proxy.py", "config/opencode.json", "plugins/mcp-fetch-timeout.ts",
               "config/transport_routes.json")

sys.path.insert(0, str(REPO / "scripts"))
import oc_upgrade_checks  # noqa: E402 — the direct shell_names()/digest unit checks beside the subprocess ones

@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    """UP-19 writes a candidate verdict: keep every test's state folder under tmp_path, never the real one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))


ALL_GROUPS = ("UP-02", "UP-03", "UP-04", "UP-05", "UP-06", "UP-07", "UP-08", "UP-09", "UP-10", "UP-11", "UP-12",
              "UP-13", "UP-14", "UP-16", "UP-17", "UP-18", "UP-20", "WR-01", "WR-02", "WR-03")
ADDED_LOCI = ("protocol/openapi.json", "protocol/src/groups/session.ts", "core/src/session.ts",
              "core/src/session/projector.ts", "core/src/session/instruction-state.ts",
              "core/src/session/model-request.ts", "core/src/session/runner/to-llm-message.ts",
              "ai/src/route/client.ts", "ai/src/effort-updates.ts", "ai/src/protocols/openai-responses.ts",
                "ai/src/protocols/open-responses.ts", "core/src/session/execution/restart.ts", "server/src/process.ts",
              "schema/src/session-event.ts", "schema/src/session-message.ts", "schema/src/event.ts", "schema/src/event-manifest.ts",
              "core/src/session/runner/step.ts", "core/src/session/runner/publish-llm-event.ts",
              "core/src/session/message-updater.ts", "core/src/session/execution.ts", "core/src/bus.ts", "core/src/plugin/host.ts",
              "plugin/src/promise/event.ts", "plugin/src/promise/plugin.ts", "plugin/src/promise/adapter.ts",
              "ai/src/route/transport/http.ts", "ai/src/protocols/openai-freeform.ts", "core/src/mcp/connection.ts",
              "core/src/job.ts", "core/src/job/list.ts", "core/src/shell/result.ts", "core/src/session/sql.ts",
              "protocol/src/groups/job.ts")

# Minimal witnesses for the pre-existing (pre-§9) checks, so a bash-level green run exercises the real script.
PREEXISTING_WITNESSES = {
    "core/src/tool.ts": 'hooks.trigger("tool", "execute.after", { ...afterEvent.result.output })\n',
    "core/src/tool-output.ts": "if (metadata?.truncated !== undefined) return result\n",
    "core/src/tool/plugin/shell.ts": 'export const name = "shell"\n',
    "core/src/tool/plugin/read.ts": 'export const name = "read"\n',
    "core/src/tool/plugin/subagent.ts": 'export const name = "subagent"\n',
    "plugin/src/promise/tool.ts": 'const hook = "execute.after"\nreadonly transform: Transform\n',
    "plugin/src/promise/model.ts": "list(providerID: string) {}\n",
    "plugin/src/promise/mcp.ts": "readonly transform: Transform\n",
    "core/src/mcp/client.ts": 'const oauth = await import("./oauth.js")\n',
}
PLUGIN_SESSION_WITNESS = '// pre-existing check witness: "context"\n'


# ───────────────────────────── helpers ─────────────────────────────

def copy_fixture(dest: Path) -> Path:
    """Copy the committed §9 candidate fixture; returns its packages/ directory."""
    shutil.copytree(FIXTURE, dest / "packages")
    return dest / "packages"


def install_preexisting_witnesses(packages: Path) -> Path:
    """Add what the pre-existing checks read (test scaffolding, never a §9 fixture file)."""
    for rel, text in PREEXISTING_WITNESSES.items():
        path = packages / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(text)
    session = packages / "plugin/src/promise/session.ts"
    session.write_text(session.read_text() + "\n" + PLUGIN_SESSION_WITNESS)
    return packages


def run_checker(packages: Path, repo: Path = REPO) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--packages", str(packages), "--repo", str(repo)],
        capture_output=True, text=True, timeout=120,
    )


def failure_count(output: str) -> int:
    match = re.search(r"^__oc_upgrade_fails__=(\d+)$", output, re.MULTILINE)
    assert match, f"the checker did not report its failure count:\n{output}"
    return int(match.group(1))


def row_marks(output: str) -> dict:
    marks = {}
    for line in output.splitlines():
        match = re.match(r"^  ([✅❌]) (UP-\d\d|WR-\d\d) ", line)
        if match:
            marks[match.group(2)] = match.group(1)
    return marks


def mutated_source(tmp_path: Path, rel: str, old: str, new: str) -> Path:
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    assert old in text, f"fixture drift: `{old}` is not in {rel}"
    path.write_text(text.replace(old, new, 1))
    return packages


def overlaid_fixture(dest: Path) -> Path:
    """The candidate fixture with the v2.3.0 overlay laid over it; returns its packages/ directory."""
    packages = copy_fixture(dest)
    shutil.copytree(OVERLAY_2_3, packages, dirs_exist_ok=True)
    return packages


def mutated_overlay(tmp_path: Path, rel: str, old: str, new: str) -> Path:
    packages = overlaid_fixture(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    assert old in text, f"overlay drift: `{old}` is not in {rel}"
    path.write_text(text.replace(old, new, 1))
    return packages


def mutated_source_many(tmp_path: Path, rel: str, pairs: tuple) -> Path:
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    for old, new in pairs:
        assert old in text, f"fixture drift: `{old}` is not in {rel}"
        text = text.replace(old, new, 1)
    path.write_text(text)
    return packages


def mutated_schema(tmp_path: Path, mutate) -> Path:
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "protocol/openapi.json"
    doc = json.loads(path.read_text())
    mutate(doc)
    path.write_text(json.dumps(doc, indent=1))
    return packages


def fake_home(tmp_path: Path, *, current: str = "2.0.24", target: str = "2.0.24",
              packages: Path | None = None, git_exit: int = 1, clone: bool = True,
              git_body: str | None = None) -> Path:
    """A throwaway HOME with a stubbed opencode binary, a fake candidate clone and a logging git stub.

    `git_body` replaces the stub's simple `exit N` body, so a test can make git materialize (or refuse) the sparse
    set while the recorded command line is asserted. No test runs a real git command."""
    home = tmp_path / "home"
    (home / ".opencode/bin").mkdir(parents=True)
    binary = home / ".opencode/bin/opencode"
    binary.write_text(f"#!/usr/bin/env bash\necho {current}\n")
    binary.chmod(0o755)
    (home / "bin").mkdir()
    git_log = home / "git.log"
    git = home / "bin/git"
    body = git_body if git_body is not None else f"exit {git_exit}\n"
    git.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> '{git_log}'\n" + body)
    git.chmod(0o755)
    root = home / "diagnostics/opencode-src"
    root.mkdir(parents=True)
    if clone:
        (root / f"opencode-v{target}").mkdir()
        shutil.copytree(packages or install_preexisting_witnesses(copy_fixture(tmp_path / "candidate")),
                        root / f"opencode-v{target}" / "packages")
    return home


def run_upgrade(home: Path, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    from test_published_source_fixture import stage_bound_worktree_view

    bound_repo = stage_bound_worktree_view(home.parent / "bound-repo", checkout=REPO)
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = f"{home}/bin:" + env["PATH"]
    env.pop("PYTHONPATH", None)
    return subprocess.run(["bash", str(bound_repo / "scripts" / "oc_upgrade.sh"), *args], capture_output=True, text=True, timeout=timeout,
                          env=env, cwd=str(bound_repo))


# ───────────────────────────── the positive contract ─────────────────────────────

def test_fixture_contract_is_green():
    result = run_checker(FIXTURE)
    assert result.returncode == 0, result.stderr
    output = result.stdout
    assert failure_count(output) == 0, output
    assert set(row_marks(output)) == set(ALL_GROUPS)
    assert all(mark == "✅" for mark in row_marks(output).values()), output
    assert "SOURCE" in output and "SCHEMA" in output
    for line in output.splitlines():
        if line.startswith("     dependency "):
            assert " · locus " in line and line.count("locus ") == 1, line
        if "⚠️  limit:" in line:
            assert len(line) > len("⚠️  limit:") + 20, line


def test_missing_ai_sources_cannot_be_green(tmp_path):
    packages = copy_fixture(tmp_path / "candidate")
    shutil.rmtree(packages / "ai/src")
    output = run_checker(packages).stdout
    assert row_marks(output).get("UP-02") == "❌", output
    assert failure_count(output) >= 1
    assert "ai/src/effort-updates.ts" in output


def test_every_source_group_names_its_locus_on_failure(tmp_path):
    packages = mutated_source(tmp_path, "core/src/session/projector.ts", "externalizeRow(db, row.data) : row.data",
                              "externalizeRow(db, row.data) : { ...row.data, content: [] }")
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-06"] == "❌"
    assert "failure meaning:" in output
    assert "core/src/session/projector.ts" in output


def bypass_consumed_link(tmp_path, uid):
    """The exact two retained F3 candidate alterations; producer/field names remain present."""
    if uid == "UP-10":
        return mutated_source(tmp_path, "core/src/session/model-request.ts",
            "headers: Object.keys(modelHook.headers).length === 0 ? undefined : modelHook.headers",
            "headers: Object.keys(modelHook.headers).length === 0 ? undefined : base.http?.headers")
    return mutated_source(tmp_path, "ai/src/protocols/open-responses.ts",
        "input: yield* lowerMessages(request, adapter),",
        'input: yield* lowerMessages(LLMRequest.update(request, { messages: request.messages.filter('
        '(message) => !(message.role === "system" && message.content.some((part) => part.type === "effort"))) }), adapter),')


@pytest.mark.parametrize("uid,locus", [("UP-10", "core/src/session/model-request.ts"),
                                       ("UP-12", "ai/src/protocols/open-responses.ts")])
def test_consumed_link_bypasses_fail_the_named_source_group(tmp_path, uid, locus):
    output = run_checker(bypass_consumed_link(tmp_path, uid)).stdout
    assert row_marks(output)[uid] == "❌", output
    assert failure_count(output) >= 1
    assert locus in output and "dependency " in output and "failure meaning:" in output
    assert "SOURCE" in output and "not candidate" in output


@pytest.mark.parametrize("uid", ["UP-10", "UP-12"])
def test_consumed_link_failure_reaches_existing_bash_exit4_and_override_policy(tmp_path, uid):
    packages = install_preexisting_witnesses(bypass_consumed_link(tmp_path, uid))
    home = fake_home(tmp_path, packages=packages)
    for flags in [("--check",), ("--check", "--force")]:
        result = run_upgrade(home, *flags, "2.0.24")
        assert result.returncode == 4, result.stdout + result.stderr
        assert row_marks(result.stdout)[uid] == "❌", result.stdout
        assert "contract check(s) failed" in result.stdout
        assert "failure meaning:" in result.stdout and "dependency " in result.stdout
    assert not (home / "git.log").exists(), "complete candidate/source checks must not acquire or install anything"


# ───────────────────────────── schema witnesses (UP-03/04/05/13) ─────────────────────────────

@pytest.mark.parametrize("mutation", ["location-required", "directory-required", "directory-type"])
def test_up03_requires_session_location_directory(mutation):
    """Mutate only the exact GET session's resolved native Location contract."""
    packages = REAL_UPSTREAMS[-1]
    doc = json.loads((packages / "protocol/openapi.json").read_text())
    spec = oc_upgrade_checks.Spec(doc)
    baseline = oc_upgrade_checks.Report()
    oc_upgrade_checks.check_up03(baseline, spec)
    assert baseline.fails == 0, baseline.render()
    info = oc_upgrade_checks.props(spec, spec.response_schema("/api/session/{sessionID}", "get"))["data"]
    info = spec.resolve(info)
    location = spec.resolve(info["properties"]["location"])
    if mutation == "location-required":
        info["required"].remove("location")
    elif mutation == "directory-required":
        location["required"].remove("directory")
    else:
        directory = spec.resolve(location["properties"]["directory"])
        directory["type"] = "number"
    changed = oc_upgrade_checks.Report()
    oc_upgrade_checks.check_up03(changed, oc_upgrade_checks.Spec(doc))
    assert changed.fails == 1, changed.render()
    assert "location" in changed.render().lower()


@pytest.mark.parametrize("mutation", [
    "query-removed", "query-style", "query-explode", "query-directory-type",
    "model-query", "model-query-fields", "model-middleware", "request-query",
    "request-directory", "middleware-selection", "model-handler",
])
def test_up13_requires_model_location_query(mutation):
    """Native schema/source positive and isolated query/selection mutations, without changing the clone."""
    packages = REAL_UPSTREAMS[-1]
    doc = json.loads((packages / "protocol/openapi.json").read_text())
    baseline = oc_upgrade_checks.Report()
    oc_upgrade_checks.check_up13(
        baseline, oc_upgrade_checks.Spec(doc), oc_upgrade_checks.SourceTree(packages, REPO),
    )
    assert baseline.fails == 0, baseline.render()
    source = oc_upgrade_checks.SourceTree(packages, REPO)
    operation = doc["paths"]["/api/model"]["get"]
    location = next(p for p in operation["parameters"] if p["name"] == "location")
    if mutation == "query-removed":
        operation["parameters"].remove(location)
    elif mutation == "query-style":
        location["style"] = "form"
    elif mutation == "query-explode":
        location["explode"] = False
    elif mutation == "query-directory-type":
        location["schema"]["properties"]["directory"] = {"type": "number"}
    else:
        rel, old, new = {
            "model-query": ("protocol/src/groups/model.ts", "query: ListQuery,", "query: Schema.Struct({}),"),
            "model-query-fields": ("protocol/src/groups/model.ts", "...LocationQuery.fields,", ""),
            "model-middleware": ("protocol/src/api.ts", ".add(ModelGroup.middleware(locationMiddleware))", ".add(ModelGroup)"),
            "request-query": ("server/src/location.ts", 'query.get("location[directory]")', 'query.get("directory")'),
            "request-directory": ("server/src/location.ts", "directory: AbsolutePath.make(directory)", "directory: AbsolutePath.make(process.cwd())"),
            "middleware-selection": ("server/src/location.ts", "locations.get(requestRef(request))", "locations.get(Location.Ref.make({ directory: process.cwd() }))"),
            "model-handler": ("server/src/handlers/model.ts", "response(models.available(ctx.query.types))", "response([])"),
        }[mutation]
        text = source.read(rel)
        assert old in text, f"Native witness drift in {rel}"
        source._cache[packages / rel] = text.replace(old, new, 1)
    changed = oc_upgrade_checks.Report()
    oc_upgrade_checks.check_up13(changed, oc_upgrade_checks.Spec(doc), source)
    assert changed.fails == 1, changed.render()
    assert "location" in changed.render().lower()


def _drop_variant(doc):
    del doc["components"]["schemas"]["Model.Ref"]["properties"]["variant"]


def _drop_idle(doc):
    info = doc["components"]["schemas"]["Session.Message.Info"]
    info["anyOf"] = [part for part in info["anyOf"] if "Idle" not in part.get("$ref", "")]


def _drop_fork_before(doc):
    schema = doc["paths"]["/api/session/{sessionID}/fork"]["post"]["requestBody"]["content"][
        "application/json"]["schema"]
    schema["properties"].pop("before")


def _drop_token_cache(doc):
    del doc["components"]["schemas"]["TokenUsage.Info"]["properties"]["cache"]


def _assistant_created_string(doc):
    doc["components"]["schemas"]["Session.Message.Assistant"]["properties"]["time"]["properties"]["created"]["type"] = "string"


def _session_created_string(doc):
    doc["components"]["schemas"]["Session.Info"]["properties"]["time"]["properties"]["created"]["type"] = "string"


@pytest.mark.parametrize(("uid", "mutate"), [
    ("UP-03", _drop_variant),
    ("UP-04", _drop_idle),
    ("UP-05", _drop_fork_before),
    ("UP-13", _drop_token_cache),
    ("UP-13", _assistant_created_string),
    ("UP-13", _session_created_string),
])
def test_schema_mutation_fails_its_group(tmp_path, uid, mutate):
    output = run_checker(mutated_schema(tmp_path, mutate)).stdout
    assert row_marks(output)[uid] == "❌", output
    assert "protocol/openapi.json" in output


def test_worktree_imports_resolve_from_this_checkout():
    """Prove the test runner exercises this worktree's scripts/, not a published snapshot."""
    assert Path(oc_upgrade_checks.__file__).resolve() == CHECKER.resolve()
    assert CHECKER.resolve().parent == (REPO / "scripts").resolve()


def _drop_message_type_param(doc):
    params = doc["paths"]["/api/session/{sessionID}/message"]["get"]["parameters"]
    doc["paths"]["/api/session/{sessionID}/message"]["get"]["parameters"] = [
        p for p in params if p.get("name") != "type"
    ]


def _drop_message_type_idle(doc):
    for p in doc["paths"]["/api/session/{sessionID}/message"]["get"]["parameters"]:
        if p.get("name") == "type":
            p["schema"]["anyOf"][0]["enum"].remove("idle")


def _drop_message_type_assistant(doc):
    for p in doc["paths"]["/api/session/{sessionID}/message"]["get"]["parameters"]:
        if p.get("name") == "type":
            p["schema"]["anyOf"][0]["enum"].remove("assistant")


def _require_message_type_param(doc):
    for p in doc["paths"]["/api/session/{sessionID}/message"]["get"]["parameters"]:
        if p.get("name") == "type":
            p["required"] = True


def _drop_assistant_model(doc):
    del doc["components"]["schemas"]["Session.Message.Assistant"]["properties"]["model"]
    doc["components"]["schemas"]["Session.Message.Assistant"]["required"].remove("model")


def _unrequire_assistant_model(doc):
    doc["components"]["schemas"]["Session.Message.Assistant"]["required"].remove("model")


def _drop_assistant_finish_error(doc):
    doc["components"]["schemas"]["Session.Message.Assistant"]["properties"]["finish"]["enum"].remove("error")


def _drop_assistant_error(doc):
    del doc["components"]["schemas"]["Session.Message.Assistant"]["properties"]["error"]


def _drop_structured_error_retry_after(doc):
    del doc["components"]["schemas"]["Session.StructuredError"]["properties"]["retryAfterMs"]


def _structured_error_status_string(doc):
    doc["components"]["schemas"]["Session.StructuredError"]["properties"]["status"]["type"] = "string"


def _drop_idle_outcome_failed(doc):
    doc["components"]["schemas"]["Session.Message.Idle"]["properties"]["outcome"]["enum"].remove("failed")


def _drop_idle_error(doc):
    del doc["components"]["schemas"]["Session.Message.Idle"]["properties"]["error"]


def _drop_get_api_model(doc):
    del doc["paths"]["/api/model"]


def _drop_model_info_limit_context(doc):
    del doc["components"]["schemas"]["Model.Info"]["properties"]["limit"]["properties"]["context"]
    doc["components"]["schemas"]["Model.Info"]["properties"]["limit"]["required"].remove("context")


def _unrequire_model_info_limit_context(doc):
    doc["components"]["schemas"]["Model.Info"]["properties"]["limit"]["required"].remove("context")


def _drop_model_info_limit_input(doc):
    del doc["components"]["schemas"]["Model.Info"]["properties"]["limit"]["properties"]["input"]


def _model_info_limit_input_string(doc):
    doc["components"]["schemas"]["Model.Info"]["properties"]["limit"]["properties"]["input"]["type"] = "string"


def _model_info_provider_id_numeric(doc):
    doc["components"]["schemas"]["Provider.ID"]["type"] = "number"


@pytest.mark.parametrize(("uid", "mutate"), [
    ("UP-04", _drop_message_type_param),
    ("UP-04", _drop_message_type_idle),
    ("UP-04", _drop_message_type_assistant),
    ("UP-04", _require_message_type_param),
    ("UP-13", _drop_assistant_model),
    ("UP-13", _unrequire_assistant_model),
    ("UP-13", _drop_assistant_finish_error),
    ("UP-13", _drop_assistant_error),
    ("UP-13", _drop_structured_error_retry_after),
    ("UP-13", _structured_error_status_string),
    ("UP-13", _drop_idle_outcome_failed),
    ("UP-13", _drop_idle_error),
    ("UP-13", _drop_get_api_model),
    ("UP-13", _drop_model_info_limit_context),
    ("UP-13", _unrequire_model_info_limit_context),
    ("UP-13", _drop_model_info_limit_input),
    ("UP-13", _model_info_limit_input_string),
    ("UP-13", _model_info_provider_id_numeric),
])
def test_split_a_live_context_schema_mutation_fails_its_group(tmp_path, uid, mutate):
    """Split A: every native live-context and turn-outcome OpenAPI pin must fail its group when mutated."""
    output = run_checker(mutated_schema(tmp_path, mutate)).stdout
    assert row_marks(output)[uid] == "❌", output
    assert "protocol/openapi.json" in output


def test_split_a_reference_resolution_survives_error_and_model_renames(tmp_path):
    """Split A schema checks follow $ref targets rather than hardcoding component names."""
    def rename(doc):
        schemas = doc["components"]["schemas"]
        schemas["Session.ErrorPayload"] = schemas.pop("Session.StructuredError")
        schemas["Catalog.ModelEntry"] = schemas.pop("Model.Info")
        schemas["Catalog.ProviderID"] = schemas.pop("Provider.ID")
        rewritten = (
            json.dumps(doc)
            .replace("#/components/schemas/Session.StructuredError", "#/components/schemas/Session.ErrorPayload")
            .replace("#/components/schemas/Model.Info", "#/components/schemas/Catalog.ModelEntry")
            .replace("#/components/schemas/Provider.ID", "#/components/schemas/Catalog.ProviderID")
        )
        doc.clear()
        doc.update(json.loads(rewritten))

    output = run_checker(mutated_schema(tmp_path, rename)).stdout
    assert failure_count(output) == 0, output


def test_split_a_client_recent_messages_and_models_transport(monkeypatch):
    """Inert oc_client transport check for Split A's bounded type-filtered messages and GET /api/model calls."""
    import oc_client

    calls = _recording_client(monkeypatch)
    assert oc_client.oc_recent_messages("ses_x", n=10, type="assistant") == [{"id": "msg_a", "type": "assistant"}]
    assert calls[0][0] == "GET" and calls[0][1].startswith("/api/session/ses_x/message?")
    assert "order=desc" in calls[0][1] and "type=assistant" in calls[0][1] and "limit=10" in calls[0][1]
    assert oc_client.oc_recent_messages("ses_x", n=1, type="idle") == [{"id": "msg_a", "type": "assistant"}]
    assert "order=desc" in calls[1][1] and "type=idle" in calls[1][1] and "limit=1" in calls[1][1]
    models = oc_client.oc_models()
    assert models == [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500000, "output": 65536}}]
    assert calls[2] == ("GET", "/api/model", None)


def test_reference_resolution_survives_a_component_rename(tmp_path):
    """The public schema may move/rename; refs must be resolved, not matched by name."""
    def rename(doc):
        schemas = doc["components"]["schemas"]
        schemas["TokenUsage.Totals"] = schemas.pop("TokenUsage.Info")
        rewritten = json.dumps(doc).replace("#/components/schemas/TokenUsage.Info",
                                           "#/components/schemas/TokenUsage.Totals")
        doc.clear()
        doc.update(json.loads(rewritten))

    output = run_checker(mutated_schema(tmp_path, rename)).stdout
    assert failure_count(output) == 0, output


def test_metadata_that_disallows_arbitrary_fields_fails_the_identity_contract(tmp_path):
    def restrict(doc):
        doc["components"]["schemas"]["Session.Metadata"]["additionalProperties"] = False
    output = run_checker(mutated_schema(tmp_path, restrict)).stdout
    assert row_marks(output)["UP-03"] == "❌", output


def test_affinity_relocated_after_prepare_is_not_request_path_use(tmp_path):
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "core/src/session/model-request.ts"
    text = path.read_text()
    marker = "const affinity = SessionAffinity.get(session)"
    assert marker in text
    path.write_text(text.replace(marker, "const affinity = session.id", 1) + "\n" + marker + "\n")
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-09"] == "❌", output
    assert "inside named" in output


@pytest.mark.parametrize("mutation", ["readonly-baseURL", "missing-request-agent", "missing-request-model"])
def test_up10_checks_each_consumed_hook_shape_not_echoes_in_other_interfaces(tmp_path, mutation):
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "plugin/src/promise/session.ts"
    text = path.read_text()
    if mutation == "readonly-baseURL":
        text = text.replace("  baseURL?: string", "  readonly baseURL?: string", 1)
    else:
        at = text.index("export interface SessionModelRequest")
        before, body = text[:at], text[at:]
        field = "agent: Agent.ID" if mutation.endswith("agent") else "model: Model.Ref"
        assert f"  readonly {field}" in body
        text = before + body.replace(f"  readonly {field}", "", 1)
    path.write_text(text)
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-10"] == "❌", output


def test_retired_usage_tap_has_no_replaceable_http_response_dependency(tmp_path):
    packages = mutated_source(tmp_path, "plugin/src/promise/session.ts", "  response: Response", "  readonly response: Response")
    output = run_checker(packages).stdout
    assert failure_count(output) == 0, output
    assert "must stay replaceable" not in output


@pytest.mark.parametrize("rel,old,new", [
    ("core/src/session/model-request.ts", 'headers: { ...base.headers },', 'headers: {},'),
    ("core/src/session/model-request.ts", 'const hasHttpHooks =\n', 'const hasHttpHooks =\n        (yield* hooks.has("session", "model.request", model.ref.providerID)) ||\n'),
    ("schema/src/session-event.ts", 'type: "session.step.streamed",\n    ...options,\n    schema: {\n      ...Base,\n      assistantMessageID: SessionMessage.ID,',
     'type: "session.step.streamed",\n    ...options,\n    schema: {\n      ...Base,'),
    ("schema/src/session-event.ts", 'type: "session.tool.input.started",\n      ...options,\n      schema: {\n        ...ToolBase,',
     'type: "session.tool.input.started",\n      ...options,\n      schema: {'),
    ("schema/src/session-event.ts", 'type: "session.execution.succeeded", ...options, schema: Base', 'type: "session.execution.succeeded", ...options, schema: {}'),
    ("schema/src/session-event.ts", 'schema: { ...Base, error: SessionError.Error }', 'schema: { error: SessionError.Error }'),
    ("schema/src/session-event.ts", 'reason: Schema.Literals(["user", "shutdown", "superseded", "inactivity"])', 'reason: Schema.String'),
    ("schema/src/event.ts", 'created: Schema.Finite,', 'created: Schema.String,'),
    ("core/src/bus.ts", 'created: yield* Clock.currentTimeMillis,', 'created: 0,'),
    ("core/src/session/execution.ts", 'SessionEvent.Execution.Succeeded, { sessionID },', 'SessionEvent.Execution.Succeeded, {},'),
    ("core/src/session/execution.ts", '{ sessionID, reason: outcome.reason }', '{ reason: outcome.reason }'),
    ("core/src/session/execution.ts", '                sessionID,\n', ''),
    ("core/src/session/runner/publish-llm-event.ts", 'SessionEvent.Step.Started, {\n      sessionID: input.sessionID,', 'SessionEvent.Step.Started, {'),
    ("core/src/session/runner/publish-llm-event.ts", 'executed: tool.providerExecuted,\n          native: native(event.providerMetadata),', 'executed: tool.providerExecuted,'),
    ("core/src/session/runner/publish-llm-event.ts", 'id: event.id,\n          input: asRecord(event.input),', 'id: assistantMessageID,\n          input: asRecord(event.input),'),
    ("core/src/session/runner/step.ts", 'if (publisher.hasStarted()) yield* publisher.streamed()', 'if (publisher.hasStarted()) yield* Effect.void'),
    ("core/src/session/message-updater.ts", 'draft.time.streamed = created', 'draft.time.created = created'),
    ("schema/src/session-message.ts", 'streamed: DateTimeUtcFromMillis.pipe(optional),', ''),
    ("ai/src/protocols/open-responses.ts", 'const metadata = providerMetadata(state, OpenAIFreeform.metadata(item.id, custom))', 'const metadata = providerMetadata(state, {})'),
    ("ai/src/protocols/openai-freeform.ts", '(custom ? { itemId, custom: true } : { itemId })', '(custom ? { custom: true } : {})'),
    ("ai/src/protocols/open-responses.ts", 'LLMEvent.toolInputStart({\n        id: item.call_id,', 'LLMEvent.toolInputStart({\n        id: item.id,'),
    ("ai/src/protocols/open-responses.ts", 'responseId: event.response.id,', 'responseId: undefined,'),
    ("ai/src/protocols/open-responses.ts", '[state.providerMetadataKey]: metadata,', 'other: metadata,'),
    ("plugin/src/promise/event.ts", 'readonly subscribe:', 'readonly list:'),
    ("plugin/src/promise/adapter.ts", 'yield* Effect.addFinalizer(() => Effect.promise(() => Promise.all(Array.from(subscriptions, (close) => close()))))', 'yield* Effect.void'),
    ("plugin/src/promise/adapter.ts", '(result) => (result.done ? close().then(() => result) : result)', '(result) => result'),
    ("plugin/src/promise/adapter.ts", 'options?.signal?.addEventListener("abort", abort, { once: true })', 'void abort'),
    ("schema/src/event-manifest.ts", 'Event.inventory(...SessionEvent.Definitions)', 'Event.inventory()'),
    ("core/src/plugin/host.ts", 'EventManifest.isServer(event) || isRpcEvent(event)', 'false'),
])
def test_observation_consumed_links_fail_the_named_upgrade_check(tmp_path, rel, old, new):
    output = run_checker(mutated_source(tmp_path, rel, old, new)).stdout
    uid = "UP-10" if old == 'headers: { ...base.headers },' else "UP-16"
    assert row_marks(output)[uid] == "❌", output
    assert rel in output and "failure meaning:" in output


def test_observation_failure_uses_existing_bash_exit4_not_a_runtime_gate(tmp_path):
    packages = install_preexisting_witnesses(mutated_source(tmp_path, "schema/src/event.ts", 'created: Schema.Finite,', 'created: Schema.String,'))
    home = fake_home(tmp_path, packages=packages)
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 4 and row_marks(result.stdout)["UP-16"] == "❌"


def test_unrelated_source_comment_does_not_change_observation_contract(tmp_path):
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "core/src/session/runner/step.ts"
    path.write_text("// harmless unrelated review comment\n" + path.read_text())
    assert failure_count(run_checker(packages).stdout) == 0


# ───────────────────────────── SOURCE witnesses ─────────────────────────────

@pytest.mark.parametrize("rel,old,new", [
    ("plugin/src/promise/tool.ts", "    input: unknown", "    readonly input: unknown"),
    ("plugin/src/promise/tool.ts", "    readonly id: Tool.CallID", "    readonly call: Tool.CallID"),
    ("plugin/src/promise/tool.ts", 'readonly status: "error"', 'readonly status: "failed"'),
    ("core/src/tool.ts", "executeTool(tool, name, event.input, context)",
     "executeTool(tool, name, input.call.input, context)"),
    ("core/src/tool.ts", "return yield* afterEvent.error", "return yield* execution.failure"),
    ("core/src/mcp/client.ts", "arguments: input.args ?? {}", "arguments: {}"),
    ("core/src/mcp/client.ts", 'Effect.promise(() => import("./oauth.js"))', "Effect.succeed(McpOAuth)"),
    ("core/src/mcp/oauth.ts", "fetch(url, { ...init, timeout: false } as BunFetchRequestInit)",
     "fetch(url, init as BunFetchRequestInit)"),
    ("core/src/mcp/oauth.ts", "const fetch = yield* FetchHttpClient.Fetch", "const fetch = globalThis.fetch"),
    ("core/src/mcp/index.ts", "args: input.args", "args: {}"),
    ("core/src/mcp/connection.ts", "state.client ? run(state.client)", "state.client ? Effect.fail(error)"),
])
def test_workflowy_key_carriage_consumed_links_fail_up14(tmp_path, rel, old, new):
    output = run_checker(mutated_source(tmp_path, rel, old, new)).stdout
    assert row_marks(output)["UP-14"] == "❌", output
    assert rel in output and "failure meaning:" in output


def test_workflowy_hook_bypass_reaches_upgrade_exit4(tmp_path):
    packages = install_preexisting_witnesses(mutated_source(tmp_path, "core/src/tool.ts",
        "executeTool(tool, name, event.input, context)", "executeTool(tool, name, input.call.input, context)"))
    home = fake_home(tmp_path, packages=packages)
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 4, result.stdout + result.stderr
    assert row_marks(result.stdout)["UP-14"] == "❌"


CONNECT_ROUTE = '"/api/experimental/mcp/:server/connect", {\n        params: { server: Schema.String },'


@pytest.mark.parametrize(("rel", "old", "new"), [
    # Method and path are bound together: neither can drift alone.
    ("protocol/src/groups/mcp.ts", 'HttpApiEndpoint.post("mcp.connect"', 'HttpApiEndpoint.put("mcp.connect"'),
    ("protocol/src/groups/mcp.ts", '"/api/experimental/mcp/:server/connect"',
     '"/api/experimental/mcp/:server/reconnect"'),
    # The route belongs to the exported factory and the API chain the server actually registers.
    ("protocol/src/groups/mcp.ts", 'HttpApiGroup.make("server.mcp")', 'HttpApiGroup.make("server.mcp2")'),
    ("protocol/src/groups/mcp.ts", "export const makeMcpGroup", "export const detachedMcpGroup"),
    ("protocol/src/api.ts", ".add(makeMcpGroup(locationMiddleware))", ".add(McpGroup)"),
    ("protocol/src/groups/location.ts", 'style: "deepObject", explode: true', 'style: "form", explode: false'),
    # The same location query the list GET carries.
    ("protocol/src/groups/mcp.ts", CONNECT_ROUTE + "\n        query: LocationQuery,",
     CONNECT_ROUTE),
    # No required request payload.
    ("protocol/src/groups/mcp.ts", CONNECT_ROUTE,
     CONNECT_ROUTE + "\n        payload: Schema.Struct({ force: Schema.Boolean }),"),
    # The NoContent reply the client treats as success.
    ("protocol/src/groups/mcp.ts", CONNECT_ROUTE + "\n        query: LocationQuery,\n        success: HttpApiSchema.NoContent,",
     CONNECT_ROUTE + "\n        query: LocationQuery,\n        success: Schema.String,"),
    # The handler is linked to the route's operation and calls service.connect with the path parameter.
    ("server/src/handlers/mcp.ts", 'HttpApiBuilder.group(Api, "server.mcp"', 'HttpApiBuilder.group(Api, "server.mcp2"'),
    ("server/src/handlers/mcp.ts", '        "mcp.connect",', '        "mcp.reconnect",'),
    ("server/src/handlers/mcp.ts", "yield* notFound(service.connect(ctx.params.server))",
     "yield* service.connect(ctx.params.server)"),
    ("server/src/handlers/mcp.ts",
     "yield* notFound(service.connect(ctx.params.server))\n          return HttpApiSchema.NoContent.make()",
     "yield* notFound(service.connect(ctx.params.server))\n          return undefined"),
])
def test_h4_connect_route_and_handler_mutations_fail_up14(tmp_path, rel, old, new):
    output = run_checker(mutated_source(tmp_path, rel, old, new)).stdout
    assert row_marks(output)["UP-14"] == "❌", output
    assert rel in output


def test_h4_route_witness_is_a_scoped_region_not_a_disconnected_occurrence(tmp_path):
    """An identical string elsewhere in the file must not stand in for the endpoint's own declaration."""
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "protocol/src/groups/mcp.ts"
    text = path.read_text().replace('HttpApiEndpoint.post("mcp.connect"', 'HttpApiEndpoint.put("mcp.connect"', 1)
    text += ('\n// reviewed elsewhere: HttpApiEndpoint.post("mcp.connect", '
             '"/api/experimental/mcp/:server/connect", { query: LocationQuery })\n')
    path.write_text(text)
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-14"] == "❌", output
    assert "must add the POST mcp.connect route" in output


@pytest.mark.parametrize("rel", [
    "protocol/src/groups/mcp.ts", "protocol/src/groups/location.ts", "protocol/src/api.ts",
    "server/src/handlers/mcp.ts",
])
def test_h4_missing_connect_sources_cannot_be_green(tmp_path, rel):
    packages = copy_fixture(tmp_path / "candidate")
    (packages / rel).unlink()
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-02"] == "❌", output
    assert rel in output


@pytest.mark.parametrize("kind", ["route", "handler", "registration"])
def test_h4_detached_declaration_cannot_replace_registered_operation(tmp_path, kind):
    packages = copy_fixture(tmp_path / "candidate")
    if kind == "route":
        path = packages / "protocol/src/groups/mcp.ts"
        text = path.read_text()
        start = text.index('    .add(\n      HttpApiEndpoint.post("mcp.connect"')
        end = text.index("    .add(", start + 1)
        removed = text[start:end]
        text = text[:start] + text[end:]
        text += '\nexport const Detached = HttpApiGroup.make("other")\n' + removed
    elif kind == "registration":
        path = packages / "protocol/src/api.ts"
        text = path.read_text()
        text = text.replace("    .add(makeMcpGroup(locationMiddleware))\n", "")
        text += '\nexport const Detached = makeMcpGroup\n'
    else:
        path = packages / "server/src/handlers/mcp.ts"
        text = path.read_text()
        start = text.index('      .handle(\n        "mcp.connect",')
        end = text.index("      .handle(", start + 1)
        removed = text[start:end]
        text = text[:start] + text[end:]
        text += '\nexport const Detached = handlers\n' + removed
    path.write_text(text)
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-14"] == "❌", output


@pytest.mark.parametrize("kind", ["route", "handler", "registration"])
def test_h4_commented_declaration_cannot_replace_registered_operation(tmp_path, kind):
    """Commented route, registration and handler text is not an active source witness."""
    packages = copy_fixture(tmp_path / "candidate")
    if kind == "registration":
        path = packages / "protocol/src/api.ts"
        text = path.read_text().replace("    .add(makeMcpGroup(locationMiddleware))",
                                        "    // .add(makeMcpGroup(locationMiddleware))")
    else:
        if kind == "route":
            path = packages / "protocol/src/groups/mcp.ts"
            start_marker = '    .add(\n      HttpApiEndpoint.post("mcp.connect"'
            end_marker = "    .add("
        else:
            path = packages / "server/src/handlers/mcp.ts"
            start_marker = '      .handle(\n        "mcp.connect",'
            end_marker = "      .handle("
        text = path.read_text()
        start = text.index(start_marker)
        end = text.index(end_marker, start + 1)
        commented = "\n".join("// " + line for line in text[start:end].split("\n")) + "\n"
        text = text[:start] + commented + text[end:]
    path.write_text(text)
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-14"] == "❌", output

@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    ("core/src/session/projector.ts", "? lt(SessionMessageTable.seq, boundary.seq)",
     "? lte(SessionMessageTable.seq, boundary.seq)", "UP-05"),
    ("core/src/session/projector.ts", "externalizeRow(db, row.data) : row.data",
     "externalizeRow(db, row.data) : { ...row.data, content: [] }", "UP-06"),
    ("core/src/session/projector.ts", "parent_id: null", "parent_id: parent.id", "UP-07"),
    ("core/src/session/model-request.ts", "Instructions.join(input.initial)", "Instructions.join([])", "UP-08"),
    ("core/src/session/model-request.ts", "const affinity = SessionAffinity.get(session)",
     "const affinity = session.id", "UP-09"),
    ("plugin/src/promise/session.ts", "headers: Record<string, string>",
     "readonly headers: Record<string, string>", "UP-10"),
    # UP-12's three specified witnesses (plus the request-path wiring witness).
    ("ai/src/protocols/open-responses.ts", "reasoning: { effort: update.effort ?? DEFAULT_EFFORT }",
     "effort: update.effort ?? DEFAULT_EFFORT", "UP-12"),
    ("ai/src/effort-updates.ts", "if (updates.at(-1)?.effort !== current)",
     "if (updates.at(-1)?.effort === current)", "UP-12"),
    ("ai/src/route/client.ts", "applyEffortUpdates(", "", "UP-12"),
    ("ai/src/protocols/openai-responses.ts", "supportsEffortUpdates,", "", "UP-12"),
    # One meaningful witness per remaining UP-14 locus, plus the copied-timestamp contract.
    ("core/src/session.ts", "instructionEntries: InstructionEntry.snapshot(db, parent.id)",
     "instructionEntries: undefined", "UP-08"),
    ("core/src/session/instruction-state.ts",
     "Instructions.renderInitial(instructions, dereference(state.initial_values, blobs))",
     "Instructions.renderInitial(instructions, {})", "UP-08"),
    ("core/src/session/runner/to-llm-message.ts",
     "Message.effort({ effort: to.effort, previous: from.effort })", "Message.effort({ effort: to.effort })",
     "UP-12"),
    ("protocol/src/groups/session.ts", "Schema.Record(Session.ID, SessionActive)",
     "Schema.Record(Session.ID, Schema.Unknown)", "UP-04"),
    ("core/src/session/projector.ts", "time_created: row.time_created", "time_created: event.created", "UP-06"),
    # The tool-layer not-sent retry's seam and the refusal message it matches.
    ("plugin/src/promise/adapter.ts", "executePromiseTool(value, input, context)",
     "promiseExecutor(tool.execute)(input, context)", "UP-17"),
    ("core/src/mcp/index.ts", 'on ${owner} "${server}" failed: ${error.message}',
     'on ${owner} "${server}" failed (${error.message})', "UP-17"),
    # The loaded-location list and per-location eviction endpoints (Manager App sweep + --activate).
    ("protocol/src/groups/debug.ts", "success: Schema.Array(Location.PublicRef),",
     "success: Schema.Array(Schema.String),", "UP-18"),
    ("protocol/src/groups/debug.ts", "query: LocationQuery,",
     "query: Schema.Unknown,", "UP-18"),
    ("protocol/src/groups/debug.ts", "success: HttpApiSchema.NoContent,",
     "success: Schema.String,", "UP-18"),
    ("server/src/handlers/debug.ts", "return Array.from(yield* RcMap.keys(locations.rcMap))",
     "return []", "UP-18"),
    ("server/src/handlers/debug.ts", "return Array.from(yield* RcMap.keys(locations.rcMap))",
     "yield* locations.get(ref); return Array.from(yield* RcMap.keys(locations.rcMap))", "UP-18"),
    ("server/src/handlers/debug.ts", "yield* locations.invalidate(requestRef(ctx.request))",
     "return undefined", "UP-18"),
    ("schema/src/location.ts", "directory: AbsolutePath,",
     "folder: AbsolutePath,", "UP-18"),
    ("schema/src/location.ts", 'Struct.omit(Ref.fields, ["workspaceID"])',
     'Struct.omit(Ref.fields, ["directory"])', "UP-18"),
])
def test_source_mutation_fails_its_group(tmp_path, rel, old, new, uid):
    output = run_checker(mutated_source(tmp_path, rel, old, new)).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


def test_up05_swapped_both_boundary_predicates_fail(tmp_path):
    """The association matters: swapping lt/lte on BOTH branches must not survive token presence."""
    packages = mutated_source_many(tmp_path, "core/src/session/projector.ts", (
        ("? lt(SessionMessageTable.seq, boundary.seq)", "? lte(SessionMessageTable.seq, boundary.seq)"),
        (": lte(SessionMessageTable.seq, boundary.seq)", ": lt(SessionMessageTable.seq, boundary.seq)"),
    ))
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-05"] == "❌", output
    assert "SAME predicate" in output


def test_removed_or_relocated_consumed_block_still_fails(tmp_path):
    """A consumed locus that moved away is a review alarm, not a silent pass."""
    packages = copy_fixture(tmp_path / "candidate")
    path = packages / "ai/src/effort-updates.ts"
    path.write_text(path.read_text().replace(
        "export const resolveEffortUpdates = (", "const resolveEffortUpdatesRelocated = (", 1))
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-12"] == "❌", output
    assert "unrecognized source block" in output


def test_up11_local_route_mutation_fails(tmp_path):
    repo = tmp_path / "repo"
    for rel in LOCAL_FILES:
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, dest)
    proxy = repo / "proxy/oc_payload_proxy.py"
    proxy.write_text(proxy.read_text().replace('"openai": "https://api.openai.com"', '"openai": "https://api.openai.example"'))
    routes_path = repo / "config/transport_routes.json"
    routes = json.loads(routes_path.read_text(encoding="utf-8"))
    for row in routes["routes"]:
        if row.get("route_id") == "openai":
            row["upstream_base"] = "https://api.openai.example"
    routes_path.write_text(json.dumps(routes, indent=2) + "\n", encoding="utf-8")
    output = run_checker(FIXTURE, repo=repo).stdout
    assert row_marks(output)["UP-11"] == "❌", output
    assert "ROUTES openai" in output


def test_up11_native_session_id_is_required(tmp_path):
    """The ChatGPT plan's prompt cache relies on OpenCode's own session-id since the affinity plugin retired."""
    packages = mutated_source(tmp_path, "core/src/plugin/provider/chatgpt.ts",
                              'evt.headers["session-id"] = session ? SessionAffinity.get(session) : evt.sessionID',
                              'evt.headers["x-other"] = evt.sessionID')
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-11"] == "❌", output
    assert "session-id" in output


# ───────────────────────────── the real script, inertly ─────────────────────────────

@pytest.mark.parametrize('rel,old,new', [
    ('core/src/session/execution/restart.ts', 'const DEFAULT_MAX_ATTEMPTS = 10', 'const DEFAULT_MAX_ATTEMPTS = 0'),
    ('core/src/session/execution/restart.ts', 'store.countResume(sessionID)', 'Promise.resolve(1)'),
    ('core/src/session/execution/restart.ts', 'if (attempts > maxAttempts)', 'if (false)'),
    ('core/src/session/execution/restart.ts', 'without repeating completed work.', 'start over.'),
    ('core/src/session/execution/restart.ts', 'Effect.when(prepareResume(sessionID))', 'Effect.when(true)'),
    ('core/src/session/execution/restart.ts', '.resume(sessionID)', '.ignore(sessionID)'),
    ('server/src/process.ts', 'Effect.forkScoped(restart.resumeSuspendedSessions)', 'Effect.void'),
    ('server/src/process.ts', 'installRestartContinuity(Context.get(context, SessionRestart.Service))', 'Effect.void'),
])
def test_restart_contract_change_fails_check_at_bash_exit4(tmp_path, rel, old, new):
    packages = install_preexisting_witnesses(mutated_source(tmp_path, rel, old, new))
    home = fake_home(tmp_path, packages=packages)
    result = run_upgrade(home, '--check', '2.0.24')
    assert result.returncode == 4, result.stdout + result.stderr
    assert row_marks(result.stdout)['WR-01'] == '❌', result.stdout
    assert rel in result.stdout


@pytest.mark.parametrize('rel,old,new', [
    ('core/src/session/execution/restart.ts', 'resume: false', 'resume: true'),
    ('core/src/session/execution/restart.ts', '"Command cancelled because the server restarted"', '"Cancelled"'),
    ('core/src/job.ts', 'if (status !== "cancelled") yield* persistBackground(next)', 'yield* persistBackground(next)'),
    ('core/src/job/list.ts', 'const status = sameGeneration ? live.info.status : row.status', 'const status = row.status'),
    ('core/src/shell/result.ts', '<shell id=', '<job id='),
    ('core/src/session/sql.ts', '"session_inbox"', '"session_queue"'),
    ('protocol/src/groups/job.ts', '"/api/experimental/job"', '"/api/job"'),
])
def test_strand_source_change_fails_wr02(tmp_path, rel, old, new):
    """WR-02: the records oc_strands reads, and the resume:false gap it covers, are pinned for review."""
    output = run_checker(mutated_source(tmp_path, rel, old, new)).stdout
    assert row_marks(output)['WR-02'] == '❌', output
    assert rel in output


def test_bash_check_is_green_on_a_complete_candidate(tmp_path):
    home = fake_home(tmp_path)
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "✅ contract holds for v2.0.24" in result.stdout
    assert "UP-12 SOURCE" in result.stdout
    assert not (home / "git.log").exists(), "a complete clone must not trigger acquisition"
    assert "__oc_upgrade_fails__" not in result.stdout


@pytest.mark.parametrize('local', [False, True])
@pytest.mark.parametrize('rollback', [False, True])
def test_upgrade_and_rollback_use_manager_only_preflight_and_warm_restart(tmp_path, rollback, local):
    """A refused connection permits both shell routes: scratch HOME/binary, real Manager check, stub restart.
    With --binary the given file (reporting the wanted version) replaces the binary and the installer is never run."""
    from test_published_source_fixture import write_bound_snapshot_manifest
    from test_service_env import stage_host_launcher

    home = fake_home(tmp_path, current='2.0.24', target='2.0.25')
    systemctl = home / 'bin/systemctl'
    systemctl.write_text("#!/bin/sh\nprintf 'HOME=/home/someone\\nPATH=/usr/bin:/bin\\nLANG=C.UTF-8\\n'\n", encoding='utf-8')
    systemctl.chmod(0o755)
    repo = tmp_path / 'repo'
    (repo / 'scripts').mkdir(parents=True)
    write_bound_snapshot_manifest(repo)
    shutil.copy2(UPGRADE, repo / 'scripts/oc_upgrade.sh')
    shutil.copy2(REPO / 'scripts/service_env.py', repo / 'scripts/service_env.py')  # the smoke call's clean environment
    shutil.copy2(REPO / 'scripts/native_surface.py', repo / 'scripts/native_surface.py')
    (repo / 'config').mkdir(exist_ok=True)
    shutil.copy2(REPO / 'config/native_surface.toml', repo / 'config/native_surface.toml')
    log = tmp_path / 'commands.log'
    stage_host_launcher(repo / 'scripts')
    (repo / 'scripts/engine').mkdir(exist_ok=True)
    shutil.copy2(REPO / 'scripts/engine/__init__.py', repo / 'scripts/engine/__init__.py')
    shutil.copy2(REPO / 'scripts/engine/identity.py', repo / 'scripts/engine/identity.py')
    # Witness the real wrapper at its inert cgroup lookup, without moving a process.
    with (repo / 'scripts/memory_cap_exec.py').open('a', encoding='utf-8') as fixture:
        fixture.write(
            '\noriginal_cgroup = cgroup\n'
            'def cgroup():\n'
            f'    with open({str(log)!r}, "a") as out:\n'
            '        out.write("smoke host exec\\n")\n'
            '    return original_cgroup()\n')
    for name, body in {
        'oc_upgrade_checks.py': 'print("__oc_upgrade_fails__=0")\n',
        'opencode_server.py': f'import sys\nopen({str(log)!r}, "a").write("manager-check " + " ".join(sys.argv[1:]) + "\\n")\n',
        'restart_oc_server.sh': f'#!/usr/bin/env bash\nprintf "restart %s\\n" "$*" >> "{log}"\necho READY\n',
    }.items():
        (repo / 'scripts' / name).write_text(body)
    (repo / 'scripts/opencode_server.py').write_text(
        f'import sys, runpy\nsys.path.insert(0, {str(REPO / "scripts")!r})\n'
        f'open({str(log)!r}, "a").write("manager-check " + " ".join(sys.argv[1:]) + "\\n")\n'
        f'runpy.run_path({str(REPO / "scripts/opencode_server.py")!r}, run_name="__main__")\n')
    version = home / 'version'
    version.write_text('2.0.24')
    binary = home / '.opencode/bin/opencode'
    binary.write_text(f'''#!/usr/bin/env bash
case "$1" in
--version) cat "{version}" ;;
upgrade) printf 'upgrade %s\\n' "$2" >> "{log}"; printf %s "$2" > "{version}" ;;
api) printf '{{"data":{{"version":"%s"}}}}\\n' "$(cat '{version}')" ;;
esac
''')
    args = ['2.0.25']
    if rollback:
        state = home / '.local/state/opencode-upgrade'
        state.mkdir(parents=True)
        (state / 'history.tsv').write_text('now\t2.0.23\t2.0.24\tupgrade\n')
        args = ['--rollback']
    want = '2.0.23' if rollback else '2.0.25'
    if local:
        kept = tmp_path / 'kept-opencode'
        kept.write_text(f'#!/usr/bin/env bash\ncase "$1" in\n--version) echo {want} ;;\n'
                        f'api) printf \'{{"data":{{"version":"{want}"}}}}\\n\' ;;\nesac\n')
        kept.chmod(0o755)
        args += ['--binary', str(kept)]
    with socket.socket() as service, socket.socket() as probe:
        service.bind(('127.0.0.1', 0))
        probe.bind(('127.0.0.1', 0))
        env = dict(os.environ, HOME=str(home), PATH=f'{home}/bin:' + os.environ['PATH'],
                   OPENCODE_BASE=f'http://127.0.0.1:{service.getsockname()[1]}', OPENCODE_PASSWORD='scratch-only',
                   OPENCODE_SERVICE_PORT=str(service.getsockname()[1]), OPENCODE_PROBE_PORT=str(probe.getsockname()[1]))
        result = subprocess.run(['bash', str(repo / 'scripts/oc_upgrade.sh'), *args], env=env,
                                cwd=repo, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    installer = [] if local else ['upgrade ' + want]
    assert log.read_text().splitlines() == [
        *installer, 'restart --warm', 'smoke host exec']
    if local:
        assert binary.read_text() == kept.read_text()
        assert f'binary is {want}' in result.stdout and f'the service reports {want}' in result.stdout
    assert '--check-managers' not in log.read_text()


def test_bash_check_keeps_the_existing_checks(tmp_path):
    home = fake_home(tmp_path)
    result = run_upgrade(home, "--check", "2.0.24")
    for expected in ("guard: tool.ts triggers execute.after",
                     'tool "shell" (the guard tail-stubs it)',
                     "seats and the ChatGPT plan's session-id: a fork's prompt-cache key is its source's",
                     "ChatGPT plan: OpenCode sets the session-id header the plan's prompt cache keys on",
                     "MCP: OpenCode sends MCP requests with timeout: false itself",
                     'ChatGPT plan: "Sign in with ChatGPT" still sends model calls to api.openai.com',
                      'openai-usage-tap: metadata-only hook/public native observation dependencies'):
        assert expected in result.stdout, expected


def test_bash_check_refuses_a_core_only_clone(tmp_path):
    packages = copy_fixture(tmp_path / "candidate")
    shutil.rmtree(packages / "ai/src")
    home = fake_home(tmp_path, packages=packages)
    (home / "diagnostics/opencode-src/opencode-v2.0.24/.git").mkdir()
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode != 0, result.stdout + result.stderr
    assert "packages/ai/src" in result.stdout + result.stderr
    assert "still missing" in result.stdout + result.stderr or "incomplete" in result.stdout + result.stderr
    assert "✅ contract holds" not in result.stdout


def test_bash_check_exit4_on_a_contract_failure_and_check_only_force(tmp_path):
    packages = install_preexisting_witnesses(copy_fixture(tmp_path / "candidate"))
    projector = packages / "core/src/session/projector.ts"
    text = projector.read_text()
    assert "externalizeRow(db, row.data) : row.data" in text
    projector.write_text(text.replace("externalizeRow(db, row.data) : row.data",
                                      "externalizeRow(db, row.data) : { ...row.data }", 1))
    home = fake_home(tmp_path, packages=packages)
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 4, result.stdout + result.stderr
    assert "UP-06" in result.stdout
    assert "contract check(s) failed" in result.stdout
    forced = run_upgrade(home, "--check", "--force", "2.0.24")
    assert forced.returncode == 4, forced.stdout + forced.stderr


def test_bash_changed_loci_lists_every_added_locus(tmp_path):
    packages = install_preexisting_witnesses(copy_fixture(tmp_path / "candidate"))
    home = fake_home(tmp_path, packages=packages, current="2.0.24", target="2.0.25")
    old = home / "diagnostics/opencode-src/opencode-v2.0.24"
    shutil.copytree(home / "diagnostics/opencode-src/opencode-v2.0.25", old)
    new = home / "diagnostics/opencode-src/opencode-v2.0.25"
    (old / "packages/ai/src/effort-updates.ts").unlink()          # new locus only in the candidate
    (new / "packages/core/src/tool/plugin/subagent.ts").unlink()  # old locus gone from the candidate
    result = run_upgrade(home, "--check", "2.0.25")
    assert "── changed since v2.0.24" in result.stdout
    for rel in ADDED_LOCI:
        assert rel in result.stdout, rel
    assert "ai/src/effort-updates.ts" in result.stdout and "new locus" in result.stdout
    assert "core/src/tool/plugin/subagent.ts" in result.stdout
    assert "removed in v2.0.25 (relocated-locus review)" in result.stdout
    assert "core/src/tool.ts" in result.stdout  # the existing entries are retained


def test_bash_fresh_clone_requests_the_ai_sparse_set(tmp_path):
    """A2 positive: a fresh clone asks git for packages/ai/src and the run is green."""
    source = install_preexisting_witnesses(copy_fixture(tmp_path / "source"))
    home = fake_home(tmp_path, clone=False, git_body=(
        "if [ \"$1\" = clone ]; then\n"
        "  for last; do dest=\"$last\"; done\n"
        "  mkdir -p \"$dest\"\n"
        "  cp -r '" + str(source) + "' \"$dest/packages\"\n"
        "  mkdir -p \"$dest/.git\"\n"
        "fi\n"
        "exit 0\n"))
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 0, result.stdout + result.stderr
    log = (home / "git.log").read_text()
    clone_line = next(line for line in log.splitlines() if line.startswith("clone"))
    assert "--branch v2.0.24" in clone_line
    sparse_line = next(line for line in log.splitlines() if "sparse-checkout set" in line)
    assert "packages/ai/src" in sparse_line and "packages/core/src" in sparse_line


def test_bash_reused_clone_adds_the_ai_sparse_set(tmp_path):
    """A2 positive: a reused core-only clone is widened with packages/ai/src, not trusted or re-cloned."""
    source = install_preexisting_witnesses(copy_fixture(tmp_path / "source"))
    home = fake_home(tmp_path, clone=False, git_body=(
        "if [ \"$1\" = -C ] && [ \"$3\" = sparse-checkout ]; then\n"
        "  dest=\"$2\"\n"
        "  cp -r '" + str(source) + "/ai/.' \"$dest/packages/ai/\"\n"
        "fi\n"
        "exit 0\n"))
    clone = home / "diagnostics/opencode-src/opencode-v2.0.24"
    (clone / "packages").mkdir(parents=True)
    for part in ("core", "protocol", "plugin", "server", "schema"):
        shutil.copytree(source / part, clone / "packages" / part)
    (clone / ".git").mkdir()
    result = run_upgrade(home, "--check", "2.0.24")
    assert result.returncode == 0, result.stdout + result.stderr
    log = (home / "git.log").read_text()
    add_line = next(line for line in log.splitlines() if "sparse-checkout add" in line)
    assert "packages/ai/src" in add_line
    assert not any(line.startswith("clone") for line in log.splitlines()), "a reusable clone must not be re-cloned"


@pytest.mark.parametrize("upstream", REAL_UPSTREAMS, ids=lambda path: path.parent.name)
def test_matches_the_installed_upstream_clone(upstream):
    if not (upstream / "protocol/openapi.json").exists():
        pytest.skip(f"no upstream {upstream.parent.name} clone installed; the committed fixtures still cover the checks")
    result = run_checker(upstream)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout


# ───────────────────────────── the v2.3.0 shapes (overlay) ─────────────────────────────

def test_overlay_v2_3_contract_is_green(tmp_path):
    """2.3.0 wrote six loci another way (pattern moves, behaviour unchanged): both shapes pass."""
    result = run_checker(overlaid_fixture(tmp_path / "candidate"))
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout
    assert set(row_marks(result.stdout)) == set(ALL_GROUPS)


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    ("core/src/session/model-request.ts", "toLLMMessages([message], input.model.ref, providerMetadataKey)",
     "toLLMMessages([], input.model.ref, providerMetadataKey)", "UP-08"),
    ("core/src/session/model-request.ts", "tools: Array.from(hooked,", "tools: Array.from(given,", "UP-08"),
    ("core/src/mcp/oauth.ts", "fetch(url, { ...init, timeout: false } as BunFetchRequestInit)",
     "fetch(url, init as BunFetchRequestInit)", "UP-14"),
    ("core/src/mcp/oauth.ts", "try: () => send(url, init)", "try: () => globalThis.fetch(url, init)", "UP-14"),
    ("core/src/session/execution.ts", "{ sessionID, error: outcome.error }", "{ error: outcome.error }", "UP-16"),
    ("core/src/session/execution.ts", "yield* publishTerminal(bus, sessionID, outcome, settlement.commit)",
     "yield* Effect.void", "UP-16"),
    ("core/src/session/runner/step.ts", "native: record.finish.native,", "native: undefined,", "UP-16"),
    ("core/src/session/execution/restart.ts", "            prepareResume,\n",
     "            () => Effect.succeed(true),\n", "WR-01"),
    ("core/src/session/execution/restart.ts", "yield* execution.resume(sessionID)", "yield* Effect.void", "WR-01"),
    ("core/src/job.ts", 'if (status !== "cancelled" && !job.settling', "if (!job.settling", "WR-02"),
])
def test_overlay_v2_3_mutation_fails_its_group(tmp_path, rel, old, new, uid):
    output = run_checker(mutated_overlay(tmp_path, rel, old, new)).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


# ───────────────────────────── the v2.3.2 Responses and Code Mode consumers ─────────────────────────────

@pytest.fixture
def consumers_v2_3_2(tmp_path):
    """Overlay just the changed consumer regions from v2.3.2 (c0ad18b) on the v2.3.0 fixture."""
    packages = overlaid_fixture(tmp_path / "candidate")
    changes = (
        ("ai/src/protocols/openai-responses.ts",
         """  return {
    ...(yield* OpenResponses.lowerConversation(updates.request, adapter)),
""",
         """  const layout = yield* lowerToolLayout(request, custom)
  const conversation = yield* OpenResponses.lowerConversation(updates.request, {
    ...adapter,
    lowerToolChanges: toolChangeLowering(layout.head.length > 0, custom),
  })
  return {
    model: conversation.model,
    input: [...layout.head, ...conversation.input],
"""),
        ("ai/src/protocols/open-responses.ts",
         """  const instructions = ProviderShared.joinText(request.system)
  return {
    model: request.model.id,
    input: yield* lowerMessages(request, adapter),
    ...(instructions ? { instructions } : {}),
""",
         """  const system = ProviderShared.joinText(request.system)
  return {
    model: request.model.id,
    input: [
      ...(system ? [{ type: "message" as const, role: "developer" as const, content: system }] : []),
      ...(yield* lowerMessages(request, adapter)),
    ],
"""),
        ("core/src/tool.ts",
         """              if (name === "execute" && codeModeTool)
                return yield* executeTool(codeModeTool, name, event.input, context)
""",
         """              if (name === "execute" && codeModeTool) {
                const run = (ctx: Tool.Context) => executeTool(codeModeTool, name, event.input, ctx)
                const background = yield* CodeModeJob.Current
                return yield* background ? background(context, run) : run(context)
              }
"""),
    )
    for rel, old, new in changes:
        path = packages / rel
        text = path.read_text()
        assert text.count(old) == 1, rel
        path.write_text(text.replace(old, new, 1))
    return packages


def test_v2_3_2_consumers_pass(consumers_v2_3_2):
    result = run_checker(consumers_v2_3_2)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    ("ai/src/protocols/openai-responses.ts", "lowerConversation(updates.request, {",
     "lowerConversation(request, {", "UP-12"),
    ("ai/src/protocols/openai-responses.ts", "input: [...layout.head, ...conversation.input]",
     "input: [...layout.head]", "UP-12"),
    ("ai/src/protocols/open-responses.ts", "...(yield* lowerMessages(request, adapter)),",
     "...(yield* lowerMessages(stripEffortUpdates(request), adapter)),", "UP-12"),
    ("core/src/tool.ts", "executeTool(codeModeTool, name, event.input, ctx)",
     "executeTool(codeModeTool, name, input.call.input, ctx)", "UP-14"),
    ("core/src/tool.ts", "background(context, run) : run(context)",
     "background(context, (ctx) => executeTool(codeModeTool, name, input.call.input, ctx)) : run(context)", "UP-14"),
])
def test_v2_3_2_consumer_bypass_fails_its_group(consumers_v2_3_2, rel, old, new, uid):
    path = consumers_v2_3_2 / rel
    text = path.read_text()
    assert text.count(old) == 1, rel
    path.write_text(text.replace(old, new, 1))
    output = run_checker(consumers_v2_3_2).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


# ───────────────────────────── the v2.4.2 shapes: Code Mode, the active list's wording, the notice wrapper ─────────────────────────────

V2_4_2_CODE_MODE = """              if (codemode && (name === "execute" || found)) {
                // Like an execute program, it moves to the background when it runs long.
                const run = (ctx: Tool.Context) =>
                  found
                    ? executeTool(found.registration, found.id, event.input, { ...ctx, codemode: true })
                    : executeTool(codemode.tool, name, event.input, ctx)
                const background = yield* CodeModeJob.Current
                return yield* background
                  ? background(context, run, full && !found ? executeOptions(event.input) : undefined)
                  : run(context)
              }
"""


@pytest.fixture
def consumers_v2_4_2(consumers_v2_3_2):
    """Overlay v2.4.2's rewritten loci (verbatim upstream excerpts) on the v2.3.2 consumer fixture: three are written
    another way with the behaviour unchanged, and the shell notice moves into BackgroundResult.render's wrapper."""
    packages = consumers_v2_3_2
    changes = (
        ("core/src/tool.ts",
         """              if (name === "execute" && codeModeTool) {
                const run = (ctx: Tool.Context) => executeTool(codeModeTool, name, event.input, ctx)
                const background = yield* CodeModeJob.Current
                return yield* background ? background(context, run) : run(context)
              }
""", V2_4_2_CODE_MODE),
        ("protocol/src/groups/session.ts",
         "Retrieve foreground Session drains currently owned by this OpenCode process. "
         "Sessions absent from the result are inactive.",
         "List the sessions whose agent is running right now in this server process. "
         "Sessions missing from the result are idle."),
        ("core/src/shell/result.ts",
         'text: `<shell id="${input.jobID ?? input.shellID}" state="${input.state}" command="${input.command}">'
         '\\n${input.text}\\n</shell>`,',
         """text: BackgroundResult.render(
      `kind="shell" id="${input.jobID ?? input.shellID}" state="${input.state}" command="${input.command}"`,
      input.text,
    ),"""),
    )
    for rel, old, new in changes:
        path = packages / rel
        text = path.read_text()
        assert text.count(old) == 1, rel
        path.write_text(text.replace(old, new, 1))
    (packages / "core/src/session/background-result.ts").write_text(
        "// ── excerpt · packages/core/src/session/background-result.ts lines 1–5 · upstream v2.4.2 ──\n"
        'export * as BackgroundResult from "./background-result.js"\n\n'
        "export function render(attributes: string, body: string) {\n"
        "  return `<background-result ${attributes}>\\n${body}\\n</background-result>`\n}\n")
    return packages


def test_v2_4_2_shapes_pass(consumers_v2_4_2):
    result = run_checker(consumers_v2_4_2)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    ("core/src/tool.ts", "executeTool(codemode.tool, name, event.input, ctx)",
     "executeTool(codemode.tool, name, input.call.input, ctx)", "UP-14"),
    ("core/src/tool.ts", "executeTool(found.registration, found.id, event.input,",
     "executeTool(found.registration, found.id, input.call.input,", "UP-14"),
    ("core/src/tool.ts", "background(context, run, full", "background(context, (ctx) => run(ctx), full", "UP-14"),
    ("protocol/src/groups/session.ts", "Sessions missing from the result are idle",
     "Sessions missing from the result may still be running", "UP-04"),
    ("core/src/shell/result.ts", '`kind="shell" id=', '`kind="job" id=', "WR-02"),
    ("core/src/session/background-result.ts", "<background-result ${attributes}>", "<result ${attributes}>", "WR-02"),
])
def test_v2_4_2_shape_change_fails_its_group(consumers_v2_4_2, rel, old, new, uid):
    path = consumers_v2_4_2 / rel
    text = path.read_text()
    assert text.count(old) == 1, rel
    path.write_text(text.replace(old, new, 1))
    output = run_checker(consumers_v2_4_2).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


# ───────────────────────────── the v2.4.5 shapes (overlay): renamed publisher, http/native carriers ─────────────────────────────

def overlaid_v2_4_5(dest: Path) -> Path:
    """The candidate fixture with the v2.4.5 overlay laid over it; returns its packages/ directory."""
    packages = copy_fixture(dest)
    shutil.copytree(OVERLAY_2_4_5, packages, dirs_exist_ok=True)
    return packages


def test_overlay_v2_4_5_contract_is_green(tmp_path):
    """2.4.5 moved the loci of eleven groups with the guarded behaviour unchanged: its shapes pass."""
    packages = overlaid_v2_4_5(tmp_path / "candidate")
    result = run_checker(packages)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout
    assert set(row_marks(result.stdout)) == set(ALL_GROUPS)


def test_overlay_v2_4_5_publisher_rename_is_the_one_read(tmp_path):
    """Without the renamed file the old name stands in only while it still exists; with neither, UP-02 names both."""
    packages = overlaid_v2_4_5(tmp_path / "candidate")
    for rel in ("core/src/session/runner/publish-stream-event.ts", "core/src/session/runner/publish-llm-event.ts"):
        (packages / rel).unlink()
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-02"] == "❌", output
    assert "publish-stream-event.ts or core/src/session/runner/publish-llm-event.ts" in output


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    # UP-09: the body's prompt-cache key (renamed `affinity`) is still the session affinity, followed to the body.
    ("core/src/session/model-request.ts", "affinity: /^ses_[0-9a-f]{64}$/.test(affinity) ? affinity.slice(4) : affinity,",
     "affinity: undefined,", "UP-09"),
    ("ai/src/protocols/shared.ts", "OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH) return request.affinity",
     "OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH) return undefined", "UP-09"),
    # UP-10: the hook's headers ride request.http.headers to the wire, and that carrier is followed end to end.
    ("core/src/session/model-request.ts",
     "http: { ...base.http, headers: Object.keys(modelHook.headers).length === 0 ? undefined : modelHook.headers },",
     "http: base.http,", "UP-10"),
    ("ai/src/route/client.ts", "headers: { ...headers, ...resolved.http?.headers }",
     "headers: { ...resolved.http?.headers, ...headers }", "UP-10"),
    ("ai/src/route/transport/http.ts", "...input.request.http?.headers,", "...input.request.headers,", "UP-10"),
    # UP-12: protocol support, the compiled body, and the `native` options carrier.
    ("ai/src/effort-updates.ts",
     "Api.record(request.model.api).protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
     "stripEffortUpdates(request)", "UP-12"),
    ("ai/src/route/client.ts", "const body = yield* api.protocol.body.from(resolved)",
     "const body = yield* api.protocol.body.from(request)", "UP-12"),
    ("ai/src/protocols/openai-responses.ts", "if (request.native?.contextManagement !== undefined) return false",
     "if (request.providerOptions?.contextManagement !== undefined) return false", "UP-12"),
    # UP-14: every Code Mode path runs the hook's input; a hook's error survives; expiry re-runs the same call.
    ("core/src/tool.ts", ": executeTool(codemode.tool, name, event.input, ctx, reachable)",
     ": executeTool(codemode.tool, name, input.call.input, ctx, reachable)", "UP-14"),
    ("core/src/tool.ts", "if (found) return yield* background(context, run)",
     "if (found) return yield* background(context, (ctx) => executeTool(found.registration, found.id, "
     "input.call.input, ctx, reachable))", "UP-14"),
    ("core/src/tool.ts", "if (error instanceof Tool.Error) return error",
     'if (error instanceof Tool.Error) return new Tool.Error({ message: "failed" })', "UP-14"),
    ("core/src/mcp/connection.ts", "return replacement ? attempt(replacement) : Effect.fail(error)",
     "return Effect.fail(error)", "UP-14"),
    ("core/src/mcp/index.ts", "            call(connection).pipe(",
     "            connection.callTool({ name: input.name, args: {}, sessionID: input.sessionID }).pipe(", "UP-14"),
    # UP-16: the renamed publisher's identities, the step's use of it and the shared native-id key.
    ("core/src/session/runner/publish-stream-event.ts",
     "bus.publish(SessionEvent.Step.Started, {\n      sessionID: input.sessionID,", "bus.publish(SessionEvent.Step.Started, {",
     "UP-16"),
    ("core/src/session/runner/step.ts", 'from "./publish-stream-event.js"', 'from "./publish-other.js"', "UP-16"),
    ("ai/src/provider.ts", "metadataKey: api.metadataKey ?? input.metadataKey ?? input.id,",
     "metadataKey: api.metadataKey,", "UP-16"),
    ("ai/src/protocols/open-responses.ts", "StreamEvent.toolInputStart({\n        id: item.call_id,",
     "StreamEvent.toolInputStart({\n        id: item.id,", "UP-16"),
    # UP-17: registration and generic ToolCallError shape for typed refusedConnection retry.
    ("core/src/tool/mcp.ts", "namespace: namespace(tool.server),", "namespace: undefined,", "UP-17"),
    ("core/src/mcp/index.ts", 'on ${owner} "${server}" failed: ${error.message}`',
     'on ${owner} "${server}" errored: ${error.message}`', "UP-17"),
    # UP-18: the list reads cached keys only.
    ("server/src/handlers/debug.ts", "return yield* locations.keys", "return yield* locations.reload", "UP-18"),
    ("core/src/location-services.ts", "const cached = Effect.map(RcMap.keys(inner.rcMap),",
     "const cached = Effect.map(RcMap.values(inner.rcMap),", "UP-18"),
    # WR-01: only prepareResume admits a resume, and an exhausted turn releases its claim with its Failed event.
    ("core/src/session/execution/restart.ts", "return yield* prepareResume(sessionID)", "return true", "WR-01"),
    ("core/src/session/execution/restart.ts",
     "                return false\n              }\n              return yield* prepareResume(sessionID)",
     "                return true\n              }\n              return yield* prepareResume(sessionID)", "WR-01"),
    ("core/src/session/execution/restart.ts", "{ commit: (seq) => store.release(sessionID, seq) }", "{}", "WR-01"),
    # WR-03: a shell being handed over is left running by the job and by the call's durable cancel.
    ("core/src/tool/plugin/shell.ts", "if (!data.automation && shell.handoffPrepared(data.shellID)) return",
     "if (!data.automation && false) return", "WR-03"),
    ("core/src/tool/plugin/shell.ts", "onSome: cancel,", "onSome: () => Effect.void,", "WR-03"),
    ("core/src/shell.ts", "handoffPrepared: (id) => daemonRuns?.get(id) !== undefined && daemon.handoffPrepared(),",
     "handoffPrepared: () => false,", "WR-03"),
    ("client/src/service-probe.ts", 'process.env["XDG_STATE_HOME"] || join(', 'process.env["XDG_CONFIG_HOME"] || join(',
     "WR-03"),
])
def test_overlay_v2_4_5_shape_change_fails_its_group(tmp_path, rel, old, new, uid):
    packages = overlaid_v2_4_5(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    assert text.count(old) == 1, f"overlay drift: `{old}` in {rel}"
    path.write_text(text.replace(old, new, 1))
    output = run_checker(packages).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


# ───────────────────────────── the v2.5.1 shapes (overlay): instruction epochs, API views, `native` events ─────────────────────────────

def overlaid_v2_5_1(dest: Path) -> Path:
    """The candidate fixture with the v2.5.1 overlay laid over it; returns its packages/ directory."""
    packages = copy_fixture(dest)
    shutil.copytree(OVERLAY_2_5_1, packages, dirs_exist_ok=True)
    return packages


def test_overlay_v2_5_1_contract_is_green(tmp_path):
    """2.5.1 moved the loci of eight groups with the guarded behaviour unchanged: its shapes pass."""
    packages = overlaid_v2_5_1(tmp_path / "candidate")
    result = run_checker(packages)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout
    assert set(row_marks(result.stdout)) == set(ALL_GROUPS)


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    # UP-08: the fork starts from the parent's state at its copied history (baseline and folded notices), else the
    # newest values; the transcript is still the stored messages through toLLMMessages.
    ("core/src/session/projector.ts",
     "InstructionState.initialize(db, event.data.sessionID, epoch.epochStart, epoch.initial, epoch)",
     "InstructionState.initialize(db, event.data.sessionID, epoch.epochStart, {}, epoch)", "UP-08"),
    ("core/src/session/instruction-state.ts", "current_values: folded?.current ?? values,", "current_values: values,",
     "UP-08"),
    ("core/src/session/instruction-state.ts",
     "if (seq >= state.through_seq) return { ...epoch, throughSeq: state.through_seq, current: state.current_values }",
     "if (seq >= state.through_seq) return { ...epoch, throughSeq: state.through_seq, current: state.initial_values }",
     "UP-08"),
    ("core/src/session/model-request.ts", "toLLMMessages([message], input.model.ref, metadataKey)",
     "toLLMMessages([], input.model.ref, metadataKey)", "UP-08"),
    # UP-09/UP-10: the hook's base URL is the model's API view; the hook still gets a copy of the request headers.
    ("core/src/session/model-request.ts", "const baseURL = base.model.api.baseURL", "const baseURL = base.model.id",
     "UP-09"),
    ("core/src/session/model-request.ts", "headers: { ...base.http?.headers },", "headers: {},", "UP-10"),
    # UP-12: protocol support through the API record, the compiled body, the unchanged request, the item's shape.
    ("ai/src/effort-updates.ts",
     "internal(request.model.api).protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
     "stripEffortUpdates(request)", "UP-12"),
    ("ai/src/route/client.ts", "const body = yield* api.protocol.body.from(resolved)",
     "const body = yield* api.protocol.body.from(request)", "UP-12"),
    ("ai/src/route/client.ts", "? Effect.succeed(request)", "? Effect.succeed(stripEffortUpdates(request))", "UP-12"),
    ("ai/src/protocols/open-responses.ts", 'readonly type: "configuration_update"', 'readonly type: "configuration"',
     "UP-12"),
    # UP-14: the shared hook fields keep the call ids; the model's input reaches the hook; Code Mode runs its result.
    ("core/src/tool.ts", "messageID: context.messageID,\n      id: context.id,",
     "messageID: context.messageID,\n      id: undefined,", "UP-14"),
    ("core/src/tool.ts", "input.call.input,\n                initialCodemode", "{},\n                initialCodemode",
     "UP-14"),
    ("core/src/tool.ts", "return yield* new Tool.Error({ message: ServerHandoff.REFUSED })",
     "return yield* executeTool(codemode.tool, name, input.call.input, context, reachable)", "UP-14"),
    ("core/src/tool.ts", ": executeTool(codemode.tool, name, event.input, ctx, reachable)",
     ": executeTool(codemode.tool, name, input.call.input, ctx, reachable)", "UP-14"),
    # UP-18: the list reads cached keys only.
    # UP-16: the events' `native` field and key, the step's key, the parser's keyed record, the public subscription.
    ("core/src/session/runner/publish-stream-event.ts",
     "executed: tool.providerExecuted,\n          native: native(event.native),",
     "executed: tool.providerExecuted,\n          native: undefined,", "UP-16"),
    ("core/src/session/runner/publish-stream-event.ts", "metadata?.[input.metadataKey]",
     "metadata?.[input.model.providerID]", "UP-16"),
    ("core/src/session/runner/step.ts", "      metadataKey,\n", '      metadataKey: "openai",\n', "UP-16"),
    ("ai/src/protocols/open-responses.ts", "[state.metadataKey]: metadata,", "openresponses: metadata,", "UP-16"),
    ("core/src/plugin/host.ts",
     "if (!input?.types?.length) return bus.subscribe().pipe(Stream.filter(isPublicEvent))",
     "if (!input?.types?.length) return Stream.never", "UP-16"),
    ("schema/src/session-event.ts",
     "schema: { ...Base, error: SessionError.Error },",
     "schema: { ...Base, error: Schema.Unknown },", "UP-16"),
    ("core/src/session/execution.ts",
     "return bus.publish(SessionEvent.Execution.Failed, { sessionID, error: outcome.error }, { commit })",
     "return bus.publish(SessionEvent.Execution.Failed, { sessionID, error: undefined }, { commit })", "UP-16"),
    ("core/src/plugin/host.ts",
     "const events = first ? bus.subscribe([first, ...rest]) : Stream.never",
     "const events = Stream.never", "UP-16"),
    # WR-02: a tool job's restart notice is still held by default, and the shell recovery passes no override.
    ("core/src/session/execution/restart.ts", "resume: notice?.resume ?? false,", "resume: notice?.resume ?? true,",
     "WR-02"),
    ("core/src/session/execution/restart.ts",
     "if (!shell || Option.isNone(info)) return yield* recoverToolJob(background, recovery)\n",
     "if (!shell || Option.isNone(info)) return yield* recoverToolJob(background, recovery, { notices, resume: true })\n",
     "WR-02"),
])
def test_overlay_v2_5_1_shape_change_fails_its_group(tmp_path, rel, old, new, uid):
    packages = overlaid_v2_5_1(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    assert text.count(old) == 1, f"overlay drift: `{old}` in {rel}"
    path.write_text(text.replace(old, new, 1))
    output = run_checker(packages).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


# ───────────────────────────── the v2.6.6 shapes (overlay): replay, provider hooks, send.ts, the doorbell sweep ─────────────────────────────

def overlaid_v2_6_6(dest: Path) -> Path:
    """The candidate fixture with the v2.6.6 overlay laid over it; returns its packages/ directory."""
    packages = copy_fixture(dest)
    shutil.copytree(OVERLAY_2_6_6, packages, dirs_exist_ok=True)
    return packages


def test_overlay_v2_6_6_contract_is_green(tmp_path):
    """2.6.6 moved the loci of nine groups with the guarded behaviour unchanged: its shapes pass."""
    packages = overlaid_v2_6_6(tmp_path / "candidate")
    result = run_checker(packages)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0, result.stdout
    assert set(row_marks(result.stdout)) == set(ALL_GROUPS)


@pytest.mark.parametrize(("rel", "old", "new", "uid"), [
    # UP-06: a fork copies each settled row's data (externalized only when media blobs are on).
    ("core/src/session/projector.ts", "data: media ? yield* SessionBlob.externalizeRow(row.data) : row.data",
     "data: media ? yield* SessionBlob.externalizeRow(row.data) : {}", "UP-06"),
    # UP-08: replay is still the stored messages through toLLMMessages, and baseTranscript still spreads it.
    ("core/src/session/model-request.ts",
     "toLLMMessages([message], input.model.ref, metadataKey, input.attachmentPaths, input.model.credentialID)",
     "toLLMMessages([], input.model.ref, metadataKey, input.attachmentPaths, input.model.credentialID)", "UP-08"),
    ("core/src/session/model-request.ts", "...replay(input),", "...replay({ ...input, messages: [] }),", "UP-08"),
    # UP-10: the hook starts from the request's headers; the transport prepares through jsonParts and sends them.
    ("core/src/session/model-request.ts", "          ...base.http?.headers,\n", "          ...{},\n", "UP-10"),
    ("ai/src/route/send.ts", ", ...input.request.http?.headers })", " })", "UP-10"),
    ("ai/src/route/transport/http.ts", "Send.prepareJson(prepareInput)", "Send.prepareRaw(prepareInput)", "UP-10"),
    # UP-12: variant lowering, protocol support, the compiled body, the effort, the input and its filter.
    ("core/src/session/runner/to-llm-message.ts", "const to = variantEffort(message.model.variant, model.providerID)",
     "const to = variantEffort(undefined, model.providerID)", "UP-12"),
    ("ai/src/effort-updates.ts",
     "httpApi(request.model)?.protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
     "stripEffortUpdates(request)", "UP-12"),
    ("ai/src/api-internal.ts", "return isCustom(api) ? undefined : api", "return undefined", "UP-12"),
    ("ai/src/route/client.ts", "yield* api.protocol.body.from(resolved))", "yield* api.protocol.body.from(request))",
     "UP-12"),
    ("ai/src/protocols/openai-responses.ts", "reasoningEffort: persistent ? undefined : updates.effort,",
     "reasoningEffort: undefined,", "UP-12"),
    ("ai/src/protocols/openai-responses.ts", "conversation.input.filter((item) => !isPersistentWireItem(item))", "[]",
     "UP-12"),
    ("ai/src/protocols/openai-responses.ts", '"clock_call_output"])', '"clock_call_output", "configuration_update"])',
     "UP-12"),
    ("ai/src/protocols/open-responses.ts", "...(servedByMeta(request) ? attachToolMedia(messages) : messages),",
     "...[],", "UP-12"),
    # UP-14: Code Mode runs the hook's input, nothing runs before `run`, and every OAuth fetch is unbounded.
    ("core/src/tool.ts", ": executeTool(codemode.tool, name, event.input, ctx, reachable)",
     ": executeTool(codemode.tool, name, input.call.input, ctx, reachable)", "UP-14"),
    ("core/src/tool.ts", "let advertised: Set<string> | undefined\n",
     "if (found) return yield* executeTool(found.registration, found.id, input.call.input, context, reachable)\n"
     "                let advertised: Set<string> | undefined\n", "UP-14"),
    ("core/src/mcp/oauth.ts", "return fetch(url, { ...init, headers, timeout: false } as BunFetchRequestInit)",
     "return fetch(url, { ...init, headers } as BunFetchRequestInit)", "UP-14"),
    # UP-16: only HTTP hooks enable the adapter, read through the scope whose model is the request's.
    ("core/src/session/model-request.ts", '(yield* hooks.has("session", "http.request", scope.model.providerID))',
     '(yield* hooks.has("session", "model.request", scope.model.providerID))', "UP-16"),
    ("core/src/session/model-request.ts",
     "const scope = { sessionID: session.id, agent: input.agent, model: model.ref, kind }",
     "const scope = { sessionID: session.id, agent: input.agent, model: input.agent.model, kind }", "UP-16"),
    # WR-01: release with the Failed event, admission only through prepareResume, the boot's scoped fork.
    ("core/src/session/execution/restart.ts",
     "commit: () => store.release(sessionID).pipe(Effect.andThen(SessionDoorbell.silence(db, sessionID))),",
     "commit: () => SessionDoorbell.silence(db, sessionID),", "WR-01"),
    ("core/src/session/execution/restart.ts", "return yield* prepareResume(sessionID)", "return true", "WR-01"),
    ("server/src/process.ts", "    withoutParentSpan,\n    Effect.forkScoped,\n", "    withoutParentSpan,\n", "WR-01"),
    ("server/src/process.ts", "yield* installRestartContinuity(context)", "yield* Effect.void", "WR-01"),
    # WR-02: a tool job's restart notice is still held by default, and the shell recovery passes no override.
    ("core/src/session/execution/restart.ts",
     "if (!shell || Option.isNone(info)) return yield* recoverToolJob(background, recovery, notices)\n",
     "if (!shell || Option.isNone(info)) return yield* recoverToolJob(background, recovery, notices, { resume: true })\n",
     "WR-02"),
    ("core/src/session/execution/restart.ts", "resume: notice?.resume ?? false,", "resume: notice?.resume ?? true,",
     "WR-02"),
    # WR-03: a handed-over backgrounded shell gets its result and is reattached with its owner's inbox.
    ("core/src/session/execution/restart.ts", "const result = ShellTool.backgroundToolResult(info, wait)",
     "const result = ShellTool.backgroundToolResult(undefined, wait)", "WR-03"),
    ("core/src/session/execution/restart.ts",
     "              sessions: notices,\n              sessionID,\n              info,\n",
     "              sessions: undefined,\n              sessionID,\n              info,\n", "WR-03"),
])
def test_overlay_v2_6_6_shape_change_fails_its_group(tmp_path, rel, old, new, uid):
    packages = overlaid_v2_6_6(tmp_path / "candidate")
    path = packages / rel
    text = path.read_text()
    assert text.count(old) == 1, f"overlay drift: `{old}` in {rel}"
    path.write_text(text.replace(old, new, 1))
    output = run_checker(packages).stdout
    assert row_marks(output)[uid] == "❌", output
    assert rel in output


def test_up17_reads_the_plugins_own_not_sent_match(tmp_path):
    """UP-17 fails if mcp-fetch-timeout.ts stops checking typed ECONNREFUSED/ConnectionRefused."""
    repo = tmp_path / "repo"
    for rel in LOCAL_FILES:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, repo / rel)
    plugin = repo / "plugins/mcp-fetch-timeout.ts"
    text = plugin.read_text()
    assert 'code === "ECONNREFUSED" || code === "ConnectionRefused"' in text
    plugin.write_text(text.replace('code === "ECONNREFUSED" || code === "ConnectionRefused"', "Boolean(code)", 1))
    packages = overlaid_v2_4_5(tmp_path / "candidate")
    output = run_checker(packages, repo=repo).stdout
    assert row_marks(output)["UP-17"] == "❌", output
    assert "refusedConnection" in output


# ───────────────────────────── WR-03: the PTY handoff --warm drives ─────────────────────────────

def wr03_block(output: str) -> str:
    lines = output.splitlines()
    at = next(i for i, line in enumerate(lines) if " WR-03 " in line)
    end = next((i for i in range(at + 1, len(lines)) if re.match(r"^  [✅❌] ", lines[i])), len(lines))
    return "\n".join(lines[at:end])


def test_wr03_passes_with_todays_path_where_shells_run_outside_the_daemon():
    """2.2.x (the base fixture) runs shells outside its process daemon: no handoff can keep them, which --warm
    handles by taking today's path, so the row passes and its limit line says so."""
    output = run_checker(FIXTURE).stdout
    assert row_marks(output)["WR-03"] == "✅", output
    assert "outside its process daemon" in wr03_block(output)


def test_wr03_checks_the_whole_handoff_where_shells_run_in_the_daemon(tmp_path):
    output = run_checker(overlaid_fixture(tmp_path / "candidate")).stdout
    assert row_marks(output)["WR-03"] == "✅", output
    assert "outside its process daemon" not in wr03_block(output)
    assert "oc_warm_handoff_check.py" in wr03_block(output)


@pytest.mark.parametrize(("rel", "old", "new"), [
    ("protocol/src/groups/persistent-pty.ts", '"/api/experimental/persistent-pty/handoff"', '"/api/persistent-pty/handoff"'),
    ("protocol/src/groups/persistent-pty.ts", "Schema.NullOr(PersistentPty.Handoff)", "PersistentPty.Handoff"),
    ("schema/src/persistent-pty.ts", "ticket: Schema.String", "token: Schema.String"),
    ("client/src/pty-handoff.ts", 'file + ".pty-handoff", "utf8"', 'file + ".handoff", "utf8"'),
    ("client/src/pty-handoff.ts", "source: { id: info.id, pid: info.pid, url: info.url },",
     "source: { pid: info.pid, url: info.url },"),
    ("client/src/pty-handoff.ts", "OPENCODE_PTY_HANDOFF: handoff == null", "OPENCODE_PTY_TICKET: handoff == null"),
    ("client/src/effect/service.ts", "PtyHandoff.environment(options.file ?? fallback(), options.env)", "options.env"),
    ("client/src/service-probe.ts", '"opencode", "service.json")', '"opencode", "server.json")'),
    ("cli/src/commands/handlers/service/start.ts", "Service.ensure(", "Service.attach("),
    ("cli/src/server-process.ts", "process.env.OPENCODE_PTY_HANDOFF", "process.env.OPENCODE_PTY_TICKET"),
    ("cli/src/server-process.ts", "pty: { handoff },", "pty: {},"),
    ("core/src/persistent-pty/index.ts", "handoffPrepared: () => Date.now() < handoffExpiresAt,", "handoffPrepared: () => false,"),
    ("core/src/tool/plugin/shell.ts", 'shell.handoffPrepared() ? Effect.void : shell.stop(info.id, "killed")',
     'shell.stop(info.id, "killed")'),
    ("core/src/tool/plugin/shell.ts", "shell.handoffPrepared() ? Effect.void : jobs.cancel(job.id)", "jobs.cancel(job.id)"),
    ("core/src/session/runner/step.ts", "input.handoffPrepared?.() === true", "input.handoffPrepared === undefined"),
    ("core/src/session/execution/restart.ts", "yield* ShellTool.reattach({\n          shell,",
     "yield* ShellTool.forget({\n          shell,"),
    ("core/src/session/execution/restart.ts", "ShellTool.backgroundToolResult(info)", "ShellTool.lostToolResult(info)"),
])
def test_wr03_handoff_change_fails_its_group(tmp_path, rel, old, new):
    output = run_checker(mutated_overlay(tmp_path, rel, old, new)).stdout
    assert row_marks(output)["WR-03"] == "❌", output
    assert rel in wr03_block(output)


@pytest.mark.parametrize(("old", "new"), [
    ("PTY_HANDOFF_ROUTE = '/api/experimental/persistent-pty/handoff'", "PTY_HANDOFF_ROUTE = '/api/pty/handoff'"),
    ("'service.json.pty-handoff'", "'service.json.ticket'"),
])
def test_wr03_our_route_and_sidecar_must_match_the_candidate(tmp_path, old, new):
    repo = tmp_path / "repo"
    for rel in LOCAL_FILES + ("scripts/opencode_server.py",):
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, dest)
    server = repo / "scripts/opencode_server.py"
    assert old in server.read_text()
    server.write_text(server.read_text().replace(old, new, 1))
    output = run_checker(overlaid_fixture(tmp_path / "candidate"), repo=repo).stdout
    assert row_marks(output)["WR-03"] == "❌", output
    assert "scripts/opencode_server.py" in wr03_block(output)


# ───────────────────────────── UP-03/UP-04 inert oc_client transport bodies ─────────────────────────────

def _recording_client(monkeypatch):
    """Stub oc_client.oc_raw (the one transport seam) and record every request it would send."""
    import oc_client

    calls = []

    def fake_raw(method, path, body=None, timeout=60, *, password=None):
        calls.append((method, path, body))
        if method == "POST" and path == "/api/session":
            return 200, {"data": {"id": "ses_new"}}
        if method == "GET" and path.startswith("/api/session?"):
            if "cursor=c2" in path:
                return 200, {"data": [{"id": "ses_last"}], "cursor": {"next": None}}
            return 200, {"data": [{"id": f"ses_{i}"} for i in range(200)], "cursor": {"next": "c2"}}
        if method == "GET" and path == "/api/session/active":
            return 200, {"data": {"ses_busy": {"type": "running"}}}
        if method == "GET" and path.endswith("/inbox"):
            return 200, {"data": [{"id": "msg_pending"}]}
        if method == "GET" and "/message?" in path:
            return 200, {"data": [{"id": "msg_a", "type": "assistant"}], "cursor": {"next": None}}
        if method == "POST" and path.endswith("/prompt"):
            return 200, {"data": {"id": "msg_1", "payload": {"text": "hello"}, "delivery": "queue"}}
        if method == "GET" and path == "/api/model":
            return 200, {"data": [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500000, "output": 65536}}]}
        if method == "GET":
            return 200, {"data": {"id": path.rsplit("/", 1)[-1]}}
        return 204, None

    monkeypatch.setattr(oc_client, "oc_raw", fake_raw)
    return calls


def test_up03_client_session_transport_bodies(monkeypatch):
    import oc_client

    calls = _recording_client(monkeypatch)
    status, created = oc_client.oc_create_session(
        title="job", agent="quick", model={"providerID": "openai", "id": "gpt", "variant": "xhigh"},
        parent="ses_parent", directory="/work")
    assert status == 200
    assert created == {"id": "ses_new"}
    assert calls[0] == ("POST", "/api/session",
                        {"title": "job", "agent": "quick",
                         "model": {"providerID": "openai", "id": "gpt", "variant": "xhigh"},
                         "parentID": "ses_parent",
                         "location": {"directory": "/work"}})
    assert oc_client.oc_session("ses_new") == {"id": "ses_new"}
    assert calls[1] == ("GET", "/api/session/ses_new", None)
    status, _ = oc_client.oc_update_session("ses_new", title="job 2")
    assert (status, calls[2]) == (204, ("PATCH", "/api/session/ses_new", {"title": "job 2"}))
    sessions = oc_client.oc_sessions(parentID="ses_parent")
    assert len(sessions) == 201 and sessions[0] == {"id": "ses_0"} and sessions[-1] == {"id": "ses_last"}
    assert calls[3][0] == "GET" and calls[3][1].startswith("/api/session?")
    assert "parentID=ses_parent" in calls[3][1] and "limit=200" in calls[3][1]
    assert calls[4] == ("GET", "/api/session?cursor=c2&limit=200", None)


def test_up04_client_prompt_model_history_status_inbox_delete(monkeypatch):
    import oc_client

    calls = _recording_client(monkeypatch)
    status, item = oc_client.oc_prompt("ses_x", "hello", delivery="queue", id="msg_1")
    assert (status, item) == (200, {"id": "msg_1", "payload": {"text": "hello"}, "delivery": "queue"})
    assert calls[0] == ("POST", "/api/session/ses_x/prompt",
                        {"text": "hello", "delivery": "queue", "id": "msg_1"})
    model = {"providerID": "openai", "id": "gpt-6.1-sol-fast", "variant": "high"}
    assert oc_client.oc_switch_model("ses_x", model)[0] == 204
    assert calls[1] == ("POST", "/api/session/ses_x/model", {"model": model})
    assert oc_client.oc_messages("ses_x", type="assistant") == [{"id": "msg_a", "type": "assistant"}]
    assert calls[2][0] == "GET" and calls[2][1].startswith("/api/session/ses_x/message?")
    assert "order=asc" in calls[2][1] and "type=assistant" in calls[2][1] and "limit=200" in calls[2][1]
    assert oc_client.oc_status() == (True, {"ses_busy": "busy"})
    assert calls[3] == ("GET", "/api/session/active", None)
    assert oc_client.oc_inbox("ses_x") == [{"id": "msg_pending"}]
    assert oc_client.oc_delete("ses_x") == (204, None)
    assert calls[5] == ("DELETE", "/api/session/ses_x", None)


def test_up09_requires_the_prepare_anchor(tmp_path):
    """The request fields must be consumed inside SessionModelRequest.prepare, not anywhere in the file."""
    packages = mutated_source(tmp_path, "core/src/session/model-request.ts",
                              'Effect.fn("SessionModelRequest.prepare")',
                              'Effect.fn("SessionModelRequest.prep")')
    output = run_checker(packages).stdout
    assert row_marks(output)["UP-09"] == "❌", output
    assert "inside SessionModelRequest.prepare" in output


# ───────────────────────────── UP-19: the shell env names (advisory) ─────────────────────────────

def ensure_shell_loci(packages: Path) -> Path:
    """The fixture keeps only the loci the checker reads; UP-19 needs the three shell files to exist to be mutated."""
    for rel in SHELL_FILES:
        path = packages / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("// fixture: no env assignment here\n")
    return packages


def test_up19_is_quiet_on_the_candidate_and_writes_a_clean_verdict(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    result = run_checker(FIXTURE)
    assert result.returncode == 0, result.stderr
    assert "UP-19" not in result.stdout
    assert failure_count(result.stdout) == 0
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    (verdict_path,) = state.glob("check-opencode-*.json")
    verdict = json.loads(verdict_path.read_text())
    assert verdict["runtime"] == "opencode" and verdict["mode"] == "candidate"
    assert verdict["version"] == "candidate" and verdict["state"] == "clean"
    (check,) = verdict["checks"]
    assert check["id"] == "shell_names" and check["required"] is False and check["state"] == "ok"
    assert check["found"] == []


def test_up19_reports_a_new_shell_name_without_failing_a_row_or_the_run(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    packages = ensure_shell_loci(copy_fixture(tmp_path / "candidate"))
    shell = packages / "core/src/tool/plugin/shell.ts"
    shell.write_text(shell.read_text() + '\ninvocation.env.OPENCODE_FIXTURE_NEW = "1"\n')
    result = run_checker(packages)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0
    assert set(row_marks(result.stdout)) == set(ALL_GROUPS)
    warnings = [line for line in result.stdout.splitlines() if "UP-19" in line]
    assert len(warnings) == 1 and "OPENCODE_FIXTURE_NEW" in warnings[0]
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    (verdict_path,) = state.glob("check-opencode-*.json")
    verdict = json.loads(verdict_path.read_text())
    assert verdict["state"] == "items"
    assert verdict["items"] == [{"surface": "env", "name": "OPENCODE_FIXTURE_NEW", "change": "new",
                                 "check": "shell_names"}]
    assert verdict["binary"]["path"] == str(packages)


def test_up19_ignores_locale_names_and_already_known_names(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    packages = ensure_shell_loci(copy_fixture(tmp_path / "candidate"))
    (packages / "core/src/pty.ts").write_text(
        'env.LC_ALL = "C.UTF-8"\nenv.LANG = "C.UTF-8"\nenv.AI_AGENT ||= "opencode"\n'
        'invocation.env.OPENCODE = "1"\ninvocation.env.AGENT = "1"\n')
    (packages / "core/src/shell.ts").write_text('env: { AGENT: "1", TERM: "xterm" }\n')
    result = run_checker(packages)
    assert result.returncode == 0
    assert "UP-19" not in result.stdout
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    verdict = json.loads(next(state.glob("check-opencode-*.json")).read_text())
    assert verdict["state"] == "clean"


def test_up19_candidate_verdict_is_keyed_by_the_scanned_tree_not_by_the_path(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    packages = ensure_shell_loci(copy_fixture(tmp_path / "candidate"))
    first = run_checker(packages)
    assert first.returncode == 0
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    (verdict_path,) = state.glob("check-opencode-*.json")
    digest = json.loads(verdict_path.read_text())["binary"]["sha256"]
    copy = tmp_path / "elsewhere" / "packages"
    shutil.copytree(packages, copy)
    second = run_checker(copy)
    assert second.returncode == 0
    verdicts = list(state.glob("check-opencode-*.json"))
    assert len(verdicts) == 1 and json.loads(verdicts[0].read_text())["binary"]["sha256"] == digest


PTY_HEAD = ('const env = {\n  ...process.env,\n  ...input.env,\n  TERM: "xterm-256color",\n'
             '  OPENCODE_TERMINAL: "1",\n')


def test_up19_reads_the_const_env_object_in_pty_ts(tmp_path, monkeypatch):
    """F4: `core/src/pty.ts` builds its terminal environment in `const env = { ... }`, not `env: { ... }`."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    packages = ensure_shell_loci(copy_fixture(tmp_path / "candidate"))
    (packages / "core/src/pty.ts").write_text(PTY_HEAD + '  OPENCODE_PTY_NEW: "1",\n} as Record<string, string>\n')
    result = run_checker(packages)
    assert result.returncode == 0, result.stderr
    assert failure_count(result.stdout) == 0
    warnings = [line for line in result.stdout.splitlines() if "UP-19" in line]
    assert len(warnings) == 1 and "OPENCODE_PTY_NEW" in warnings[0], result.stdout
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    (verdict_path,) = state.glob("check-opencode-*.json")
    verdict = json.loads(verdict_path.read_text())
    assert verdict["state"] == "items"
    assert verdict["items"] == [{"surface": "env", "name": "OPENCODE_PTY_NEW", "change": "new",
                                 "check": "shell_names"}]


def test_up19_rejects_equality_comparisons_and_reads_a_nullish_assignment(tmp_path, monkeypatch):
    """F4: `env.X === "1"` is a comparison, `env.X ??= "1"` is an assignment."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    equal = ensure_shell_loci(copy_fixture(tmp_path / "equal"))
    (equal / "core/src/pty.ts").write_text('if (invocation.env.OPENCODE_COMPARE === "1") { use() }\n')
    quiet = run_checker(equal)
    assert quiet.returncode == 0, quiet.stderr
    assert "UP-19" not in quiet.stdout
    nullish = ensure_shell_loci(copy_fixture(tmp_path / "nullish"))
    (nullish / "core/src/pty.ts").write_text('invocation.env.OPENCODE_NULLISH ??= "1"\n')
    result = run_checker(nullish)
    assert result.returncode == 0, result.stderr
    warnings = [line for line in result.stdout.splitlines() if "UP-19" in line]
    assert len(warnings) == 1 and "OPENCODE_NULLISH" in warnings[0], result.stdout
    digest = oc_upgrade_checks.shell_tree_digest(nullish)
    state = home / ".local" / "state" / "opencode-companion" / "native-surface"
    verdict = json.loads((state / f"check-opencode-{digest[:12]}.json").read_text())
    assert verdict["items"] == [{"surface": "env", "name": "OPENCODE_NULLISH", "change": "new",
                                 "check": "shell_names"}]


def test_shell_names_reads_pty_ts_and_a_real_release_stays_quiet(tmp_path):
    """F4: `shell_names()` sees pty.ts itself, and a real upstream tree gains no unknown from the wider scan."""
    packages = ensure_shell_loci(copy_fixture(tmp_path / "candidate"))
    (packages / "core/src/pty.ts").write_text(PTY_HEAD + '} as Record<string, string>\n')
    assert oc_upgrade_checks.shell_names(oc_upgrade_checks.SourceTree(packages, REPO)) == ["OPENCODE_TERMINAL"]
    real = Path("/home/daniel347x/diagnostics/opencode-src/opencode-v2.4.5/packages")
    if not (real / "core/src/pty.ts").is_file():
        pytest.skip("the v2.4.5 source tree is not on this machine")
    assert "OPENCODE_TERMINAL" in oc_upgrade_checks.shell_names(oc_upgrade_checks.SourceTree(real, REPO))
    result = run_checker(real)
    assert result.returncode == 0, result.stderr
    assert "UP-19" not in result.stdout
    assert failure_count(result.stdout) == 0
    digest = oc_upgrade_checks.shell_tree_digest(real)
    state = Path.home() / ".local" / "state" / "opencode-companion" / "native-surface"
    verdict = json.loads((state / f"check-opencode-{digest[:12]}.json").read_text())
    assert verdict["state"] == "clean" and verdict["items"] == []
