"""Offline tests for scripts/claude_version.sh: every command against a scratch HOME.

The fake install mirrors the native layout (``~/.local/bin/claude`` a symlink into
``~/.local/share/claude/versions/``); each fake binary is a tiny shell script that answers
``--version`` with its own file name and fakes ``install <version>`` like the official installer
(copy into ``versions/``, repoint the launcher, log the call). Nothing here touches the live install.
Runs in WSL/Linux: ``python3 -m pytest scripts/test_claude_version.py -q``.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO = SCRIPTS_DIR.parent
WRAPPER = SCRIPTS_DIR / "claude_version.sh"

pytestmark = pytest.mark.skipif(os.name != "posix", reason="symlinks and shell fakes: WSL/Linux only")

STDIO_PROBE_SH = """if [ "$1" = "-p" ]; then
  while IFS= read -r line; do
    rid=$(printf '%s\\n' "$line" | sed -n 's/.*"request_id"[[:space:]]*:[[:space:]]*"\\([^"]*\\)".*/\\1/p')
    [ -n "$rid" ] && printf '{"type":"control_response","response":{"subtype":"success","request_id":"%s"}}\\n' "$rid"
    case "$line" in
      *'"end_session"'*) exit 0 ;;
      *'"type": "user"'*|*'"type":"user"'*)
        if [ -n "${ANTHROPIC_BASE_URL:-}" ]; then
          python3 -c 'import json,os,sys,urllib.request; msg=json.loads(sys.argv[1])["message"]; ttl=os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL"); cc={"type":"ephemeral",**({"ttl":ttl} if ttl else {})}; body={"system":[{"type":"text","text":"billing"},{"type":"text","text":"sdk","cache_control":cc},{"type":"text","text":"prompt","cache_control":cc}],"messages":[msg,{"role":"system","content":[{"type":"text","text":"# Environment","cache_control":cc}]}]}; urllib.request.urlopen(urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"]+"/v1/messages",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})).read()' "$line" >/dev/null 2>&1 || true
          printf '{"type":"result","subtype":"success","is_error":false,"result":"OK"}\\n'
          exit 0
        fi
        ;;
    esac
  done
  exit 0
fi
"""

FAKE = "#!/bin/sh\n" + STDIO_PROBE_SH + """me=$(readlink -f "$0")
if [ "$1" = "--version" ]; then echo "$(basename "$me") (Claude Code)"; exit 0; fi
if [ "$1" = "install" ]; then
  echo "install $2" >> "$HOME/install.log"
  cp "$me" "$HOME/.local/share/claude/versions/$2"
  ln -sfn "$HOME/.local/share/claude/versions/$2" "$HOME/.local/bin/claude"
  exit 0
fi
exit 0
"""

SETTINGS = {"permissions": {"allow": ["Bash"]}, "model": "opus", "autoUpdatesChannel": "latest", "theme": "dark"}

# A fake installer that creates the scratch HOME's directories itself (the real one does), can install the newest
# release when no version is given, and reports a configurable exit code. It never downloads anything.
FAKE_INSTALLER = "#!/bin/sh\n" + STDIO_PROBE_SH + """me=$(readlink -f "$0")
if [ "$1" = "--version" ]; then echo "$(basename "$me") (Claude Code)"; exit 0; fi
if [ "$1" = "install" ]; then
  mkdir -p "$HOME/.local/share/claude/versions" "$HOME/.local/bin"
  v="${2:-2.1.401}"
  echo "install $v" >> "$HOME/install.log"
  cp "$me" "$HOME/.local/share/claude/versions/$v"
  ln -sfn "$HOME/.local/share/claude/versions/$v" "$HOME/.local/bin/claude"
  [ -f "$HOME/.fail-install" ] && exit 7
  exit 0
fi
exit 0
"""

# A fake native installer that honours XDG_DATA_HOME as the real one does, and records the destination it resolved
# plus the NAME (never a value) of each isolation variable it can still see, to $FAKE_LOG — an absolute path outside
# the scratch HOME, so the record survives cmd_check's own cleanup.
FAKE_XDG_INSTALLER = "#!/bin/sh\n" + STDIO_PROBE_SH + """me=$(readlink -f "$0")
if [ "$1" = "--version" ]; then echo "$(basename "$me") (Claude Code)"; exit 0; fi
if [ "$1" = "install" ]; then
  v="${2:-2.1.401}"
  data="${XDG_DATA_HOME:-$HOME/.local/share}"
  dest="$data/claude/versions/$v"
  mkdir -p "$(dirname "$dest")"
  cp "$me" "$dest"
  {
    echo "destination $dest"
    env | sed 's/=.*//' | grep -E '^(XDG_DATA_HOME|XDG_STATE_HOME|XDG_CACHE_HOME|XDG_CONFIG_HOME|CLAUDE_CONFIG_DIR)$' | sed 's/^/leaked /'
  } >> "$FAKE_LOG"
  exit 0
fi
exit 0
"""


def make_home(tmp_path, versions=("2.1.296", "2.1.299", "2.1.300"), current="2.1.300", settings=SETTINGS,
              fake=FAKE):
    home = tmp_path / "home"
    vdir = home / ".local/share/claude/versions"
    vdir.mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    for version in versions:
        (vdir / version).write_text(fake)
        (vdir / version).chmod(0o755)
    os.symlink(vdir / current, home / ".local/bin/claude")
    (home / ".claude").mkdir()
    if settings is not None:
        (home / ".claude/settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    (home / ".claude.json").write_text(json.dumps(
        {"installMethod": "native", "autoUpdates": False, "autoUpdatesProtectedForNative": True}))
    return home


def run(home, *args, wrapper=WRAPPER, env_extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("DISABLE_AUTOUPDATER", "DISABLE_UPDATES", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")}
    env["HOME"] = str(home)
    env.update(env_extra or {})
    result = subprocess.run(["bash", str(wrapper), *args], env=env, capture_output=True, text=True, timeout=300)
    return result.returncode, result.stdout + result.stderr


@pytest.fixture(scope="session")
def bound_repo(tmp_path_factory):
    """A bound view of this checkout, so the wrapper runs THIS commit's claude_version.py, not origin/main's."""
    from test_published_source_fixture import stage_bound_worktree_view
    return stage_bound_worktree_view(tmp_path_factory.mktemp("bound") / "repo", checkout=REPO)


def run_bound(home, bound, *args, env_extra=None):
    return run(home, *args, wrapper=bound / "scripts/claude_version.sh", env_extra=env_extra)


def target(home):
    return Path(os.readlink(home / ".local/bin/claude")).name


def settings(home):
    return json.loads((home / ".claude/settings.json").read_text())


def tree(home):
    """Every path with its kind, link target or content: a dry run must leave this unchanged."""
    out = {}
    for path in sorted(home.rglob("*")):
        if path.is_symlink():
            out[str(path)] = ("link", os.readlink(path))
        elif path.is_file():
            out[str(path)] = ("file", path.read_bytes(), path.stat().st_mtime_ns)
        else:
            out[str(path)] = ("dir",)
    return out


def test_status_reports_layout_and_update_state(tmp_path):
    home = make_home(tmp_path)
    code, out = run(home, "status")
    assert code == 0, out
    assert "Claude Code now:   2.1.300" in out
    assert "versions on disk:  2.1.296, 2.1.299, 2.1.300" in out
    assert "auto-update:       ON" in out
    assert "ignored on this native install" in out
    assert "known-good:        none recorded yet" in out
    assert "rollback default:  2.1.299" in out


def test_mark_good_records_and_keeps_a_hard_link(tmp_path):
    home = make_home(tmp_path)
    code, out = run(home, "mark-good", "--note", "Manager-Session-184")
    assert code == 0, out
    record = json.loads((home / ".local/state/opencode-companion/claude-code-known-good.json").read_text())
    (entry,) = record["good"]
    assert entry["version"] == "2.1.300" and entry["note"] == "Manager-Session-184" and len(entry["sha256"]) == 64
    copy = Path(entry["kept_copy"])
    assert copy.stat().st_ino == (home / ".local/share/claude/versions/2.1.300").stat().st_ino
    code, out = run(home, "status")
    assert "2.1.300    installed" in out and "current · known-good" in out


def test_mark_good_keeps_copies_only_for_the_newest_good_versions(tmp_path):
    home = make_home(tmp_path)
    for version in ("2.1.296", "2.1.299", "2.1.300"):
        assert run(home, "mark-good", version)[0] == 0
    record = json.loads((home / ".local/state/opencode-companion/claude-code-known-good.json").read_text())
    kept = {e["version"]: e["kept_copy"] for e in record["good"]}
    assert kept["2.1.296"] is None and kept["2.1.299"] and kept["2.1.300"]
    assert not (home / ".local/state/opencode-companion/claude-code-known-good/2.1.296").exists()


def test_rollback_defaults_to_known_good_freezes_and_keeps_other_keys(tmp_path):
    home = make_home(tmp_path, versions=("2.1.296", "2.1.299", "2.1.300", "2.1.301"), current="2.1.301")
    assert run(home, "mark-good", "2.1.299")[0] == 0
    assert run(home, "mark-good", "2.1.300")[0] == 0
    code, out = run(home, "rollback")
    assert code == 0, out
    assert target(home) == "2.1.300"
    assert "reports: 2.1.300 (Claude Code)" in out and "claude_restart.sh --close-idle --launch-manager" in out
    new = settings(home)
    assert new.pop("env") == {"DISABLE_AUTOUPDATER": "1"}
    assert new == SETTINGS
    backups = list((home / ".claude").glob("settings.json.bak-claude-version-*"))
    assert len(backups) == 1 and json.loads(backups[0].read_text()) == SETTINGS
    code, out = run(home, "status")
    assert "FROZEN" in out


def test_rollback_without_record_takes_newest_older_on_disk(tmp_path):
    home = make_home(tmp_path)
    code, out = run(home, "rollback", "--no-freeze")
    assert code == 0, out
    assert target(home) == "2.1.299"
    assert "env" not in settings(home)


def test_rollback_restores_a_pruned_known_good_from_its_kept_copy(tmp_path):
    home = make_home(tmp_path)
    assert run(home, "mark-good", "2.1.299")[0] == 0
    (home / ".local/share/claude/versions/2.1.299").unlink()   # what the installer's pruning does
    code, out = run(home, "rollback")
    assert code == 0, out
    assert "from the kept copy" in out and target(home) == "2.1.299"
    assert not (home / "install.log").exists()


def test_rollback_downloads_a_version_that_is_gone(tmp_path):
    home = make_home(tmp_path)
    code, out = run(home, "rollback", "2.1.250")
    assert code == 0, out
    assert (home / "install.log").read_text().strip() == "install 2.1.250"
    assert target(home) == "2.1.250"


def test_dry_runs_change_nothing(tmp_path):
    home = make_home(tmp_path)
    before = tree(home)
    for args in (("rollback", "--dry-run"), ("rollback", "2.1.250", "--dry-run"), ("freeze", "--dry-run"),
                 ("mark-good", "--dry-run")):
        code, out = run(home, *args)
        assert code == 0, out
        assert "DRY RUN" in out
    assert tree(home) == before


def test_freeze_unfreeze_round_trip(tmp_path):
    home = make_home(tmp_path)
    assert run(home, "freeze")[0] == 0
    code, out = run(home, "freeze")
    assert "already frozen" in out
    assert settings(home)["env"] == {"DISABLE_AUTOUPDATER": "1"}
    code, out = run(home, "unfreeze", "--dry-run")
    assert "DRY RUN" in out and settings(home)["env"] == {"DISABLE_AUTOUPDATER": "1"}
    code, out = run(home, "unfreeze")
    assert code == 0 and "back on" in out
    assert settings(home) == SETTINGS
    assert (home / ".claude/settings.json").read_text().endswith("\n")


def test_unfreeze_keeps_other_env_entries(tmp_path):
    home = make_home(tmp_path, settings={**SETTINGS, "env": {"FOO": "bar"}})
    assert run(home, "freeze")[0] == 0
    assert settings(home)["env"] == {"FOO": "bar", "DISABLE_AUTOUPDATER": "1"}
    assert run(home, "unfreeze")[0] == 0
    assert settings(home)["env"] == {"FOO": "bar"}


def test_freeze_creates_settings_when_missing(tmp_path):
    home = make_home(tmp_path, settings=None)
    assert run(home, "freeze")[0] == 0
    assert settings(home) == {"env": {"DISABLE_AUTOUPDATER": "1"}}


def test_refusals(tmp_path):
    home = make_home(tmp_path, versions=("2.1.300",))
    code, out = run(home, "rollback")
    assert code == 3 and "REFUSED" in out
    code, out = run(home, "mark-good", "2.1.299")
    assert code == 3 and "not on disk" in out
    launcher = home / ".local/bin/claude"
    launcher.unlink()
    launcher.write_text("#!/bin/sh\n")
    code, out = run(home, "rollback", "2.1.300")
    assert code == 3 and "not a symlink" in out
    (home / ".claude/settings.json").write_text("{ broken")
    code, out = run(home, "freeze")
    assert code == 3 and "not valid JSON" in out


# ------------------------------------------------------------------- check, update and the verdict line (V3)

def sha12(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def test_check_of_a_binary_file_writes_its_verdict_and_a_missing_path_exits_one(bound_repo, tmp_path):
    home = make_home(tmp_path)
    state = tmp_path / "state"
    fixture = tmp_path / "2.1.355"
    fixture.write_text("#!/bin/sh\n" + STDIO_PROBE_SH + "CLAUDE_CODE_SESSION_ID=fixture\n")
    fixture.chmod(0o755)
    code, out = run_bound(home, bound_repo, "check", str(fixture), "--state-root", str(state))
    assert code == 0, out
    verdict = json.loads((state / f"check-claude-{sha12(fixture)}.json").read_text())
    assert verdict["version"] == "2.1.355" and verdict["mode"] == "static"
    assert verdict["binary"]["path"] == str(fixture.resolve())
    written = set(state.glob("check-*"))
    code, out = run_bound(home, bound_repo, "check", str(tmp_path / "missing"), "--state-root", str(state))
    assert code == 1 and "neither an existing file nor a version number" in out
    assert set(state.glob("check-*")) == written


def test_check_of_a_version_not_on_disk_stages_under_a_scratch_home_and_leaves_the_real_install_untouched(bound_repo, tmp_path):
    home = make_home(tmp_path, versions=("2.1.300",), fake=FAKE_INSTALLER)
    state = tmp_path / "state"
    versions_before = {p.name: p.read_bytes() for p in (home / ".local/share/claude/versions").iterdir()}
    code, out = run_bound(home, bound_repo, "check", "2.1.355", "--state-root", str(state))
    assert code == 0, out
    assert not (home / "install.log").exists()                      # the scratch HOME took the install
    assert {p.name: p.read_bytes() for p in (home / ".local/share/claude/versions").iterdir()} == versions_before
    assert target(home) == "2.1.300"
    (verdict_path,) = state.glob("check-claude-*.json")
    assert json.loads(verdict_path.read_text())["version"] == "2.1.355"


def test_staging_scrubs_the_xdg_names_and_claude_config_dir(bound_repo, tmp_path):
    """F2: the staged installer never sees the caller's XDG dirs or CLAUDE_CONFIG_DIR, so it writes only scratch."""
    home = make_home(tmp_path, versions=("2.1.300",), fake=FAKE_XDG_INSTALLER)
    outside = {name: tmp_path / "external" / name
               for name in ("data", "state", "cache", "config", "claude-config")}
    for path in outside.values():
        path.mkdir(parents=True)
    log = tmp_path / "installer.log"
    state = tmp_path / "state"
    code, out = run_bound(home, bound_repo, "check", "2.1.355", "--state-root", str(state), env_extra={
        "XDG_DATA_HOME": str(outside["data"]),
        "XDG_STATE_HOME": str(outside["state"]),
        "XDG_CACHE_HOME": str(outside["cache"]),
        "XDG_CONFIG_HOME": str(outside["config"]),
        "CLAUDE_CONFIG_DIR": str(outside["claude-config"]),
        "FAKE_LOG": str(log),
    })
    assert code == 0, out
    (verdict_path,) = state.glob("check-claude-*.json")
    staged = Path(json.loads(verdict_path.read_text())["binary"]["path"])
    assert "claude-check-" in str(staged) and staged.name == "2.1.355"
    lines = log.read_text().splitlines()
    # (a) the fake installer honoured the scratch HOME; (b) the five names never reached it; (c) nothing was written.
    assert any(line.startswith("destination ") and "claude-check-" in line and line.endswith("/2.1.355")
               for line in lines), lines
    assert [line for line in lines if line.startswith("leaked ")] == []
    for name, path in outside.items():
        assert list(path.iterdir()) == [], (name, list(path.iterdir()))


def test_check_of_the_installed_launcher_target_without_a_target(bound_repo, tmp_path):
    home = make_home(tmp_path, fake=FAKE_INSTALLER)
    state = tmp_path / "state"
    code, out = run_bound(home, bound_repo, "check", "--state-root", str(state))
    assert code == 0, out
    verdict = json.loads(next(state.glob("check-claude-*.json")).read_text())
    assert verdict["version"] == "2.1.300"
    assert verdict["binary"]["path"] == str((home / ".local/share/claude/versions/2.1.300").resolve())
    (home / ".local/bin/claude").unlink()
    code, out = run_bound(home, bound_repo, "check", "--state-root", str(state))
    assert code == 1 and "no launcher" in out


def test_mark_good_prints_the_verdict_state_beside_the_version(bound_repo, tmp_path):
    home = make_home(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    binary = home / ".local/share/claude/versions/2.1.300"
    (state / f"check-claude-{sha12(binary)}.json").write_text(json.dumps({"state": "clean"}))
    code, out = run_bound(home, bound_repo, "mark-good", "--state-root", str(state))
    assert code == 0, out
    assert "verdict: clean" in out
    empty = tmp_path / "empty-state"
    code, out = run_bound(home, bound_repo, "mark-good", "--state-root", str(empty))
    assert code == 0, out
    assert "verdict: none" in out


def test_update_with_a_version_checks_first_and_returns_the_installers_exact_exit_code(bound_repo, tmp_path):
    home = make_home(tmp_path, fake=FAKE_INSTALLER)
    state = tmp_path / "state"
    code, out = run_bound(home, bound_repo, "update", "2.1.355", "--state-root", str(state))
    assert code == 0, out
    assert "check claude 2.1.355" in out
    assert (home / "install.log").read_text().strip() == "install 2.1.355"
    assert (home / ".local/share/claude/versions/2.1.355").is_file()
    (verdict_path,) = state.glob("check-claude-*.json")
    verdict = json.loads(verdict_path.read_text())
    assert verdict["state"] == "inconclusive"       # a fixture binary has no anchored session list
    assert verdict["version"] == "2.1.355"
    # A red or inconclusive verdict never refuses the install: the installer's own exit code comes back.
    (home / "install.log").unlink()
    (home / ".fail-install").touch()   # the scratch staging succeeds; the real install fails
    code, out = run_bound(home, bound_repo, "update", "2.1.356", "--state-root", str(tmp_path / "state2"))
    assert code == 7, out
    assert (home / "install.log").read_text().strip() == "install 2.1.356"
    assert "candidate verdict above stands" in out


def test_update_without_a_version_runs_the_installer_then_checks_post_install(bound_repo, tmp_path):
    home = make_home(tmp_path, fake=FAKE_INSTALLER)
    state = tmp_path / "state"
    code, out = run_bound(home, bound_repo, "update", "--state-root", str(state))
    assert code == 0, out
    assert "install 2.1.401" in (home / "install.log").read_text()
    assert target(home) == "2.1.401"
    verdict = json.loads(next(state.glob("check-claude-*.json")).read_text())
    assert verdict["mode"] == "post-install" and verdict["version"] == "2.1.401"
    assert "check claude 2.1.401" in out
