"""P1.2 tests for I-3 (scripts/engine/identity.py) and I-13 (config/field_ownership.toml)."""
from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
import sys
import tomllib
import types

import pytest

from engine import identity
from engine.identity import (
    DEFAULT_OWNERSHIP_CONFIG,
    INIT_CGROUP_NS,
    IdentityRefused,
    attested_unit,
    load_extension_fillers,
    load_non_session_actors,
    session_identity,
)
from engine.state import (
    BoundFillerContext,
    CoreExtensions,
    FillerLoadError,
    StateRefused,
    VALID_EXTENSION_INTERFACES,
    VALID_FILLER_STORE_MODULES,
    messages,
    programs,
    require_executable_filler,
    schema,
    seal_write_modules,
    sessions,
)
from engine.store import Store


def _make_ns_link(tmp_path: Path, target: str = INIT_CGROUP_NS, name: str = "ns_cgroup") -> Path:
    link = tmp_path / name
    link.symlink_to(target)
    return link


def _make_cgroup(tmp_path: Path, content: str, name: str = "cgroup") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_job_and_app_attested_by_system_unit_cgroup(tmp_path):
    ns_link = _make_ns_link(tmp_path)

    # 1. Fixture TOML proves BOTH "job" and "app" attestation via config_path= (CQ-1 ruling [ap:IEYPRD]).
    fixture_toml = tmp_path / "fixture_ownership.toml"
    fixture_toml.write_text(
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["mail_send", "own_failure", "marks", "pause"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-boom"\n'
        'kind = "job"\n'
        'unit = "oc-boom.service"\n'
        'acts = ["own_failure", "notice"]\n',
        encoding="utf-8",
    )
    app_cg = _make_cgroup(tmp_path, "0::/system.slice/oc-manager-app.service\n", name="cg_app")
    job_cg = _make_cgroup(tmp_path, "0::/system.slice/oc-boom.service\n", name="cg_job")

    assert attested_unit(app_cg, ns_link=ns_link, environ={}, config_path=fixture_toml) == (
        "app", "oc-manager-app",
    )
    assert attested_unit(job_cg, ns_link=ns_link, environ={}, config_path=fixture_toml) == (
        "job", "oc-boom",
    )

    # 2. Production config lists all 43 non-session actors (42 jobs + app:oc-manager-app):
    #    9 B4 jobs + F4's optimizer + Unit 4 4b+4c's engine-alert & infra-watch
    #    + Unit 7 7i-a's 4 F2 jobs + Unit 4 4c-f5's phone-links + Unit 3 3l's login-watch
    #    + Unit 3 3k's session-recover + Unit 2 F4's mem-ingest & mem-claims notice act
    #    + Unit 2 owed-2's usage-db-sample & usage-db-backup + Unit 3 H3's oc-payload-proxy
    #    + Unit 7 chunk 2's oc-archive-daily archive_target act + G1's archive_program act
    #    + Unit 8 O1's oc-standing-recover & oc-check-in
    #    + Unit 4 M3's oc-seat-cutoff, oc-access-heal, oc-workflowy-tab & oc-windows-watch
    #    + C0's app:oc-manager-app with its existing acts and revision 8 away_control
    #    + Unit 3 H4's job:oc-opencode-restart
    #    + Unit 8 O7's 6 wsl-backup-{15m,1h,6h,daily,library,weekly} jobs (backup_deadline act)
    #    + K1's 4 Unit 9 system jobs (oc-census, oc-export, oc-vitals, oc-wfsize).
    #    + lifecycle's replacement job and [ap:BIVE2U] rev 8's on-demand catch-up job.
    raw_prod = tomllib.load(DEFAULT_OWNERSHIP_CONFIG.open("rb"))
    expected_actors = {
        "oc-boom": ("job", ["own_failure", "notice", "scheduled_start", "close"]),
        "oc-allocator-loop": ("job", ["own_failure"]),
        "oc-memory-cap-watch": ("job", ["own_failure", "notice"]),
        "oc-tripwire": ("job", ["own_failure", "notice", "interrupt_all"]),
        "usage-db-build": ("job", ["own_failure", "notice"]),
        "oc-upgrade-watch": ("job", ["own_failure", "notice"]),
        "oc-base-warm": ("job", ["own_failure", "warm_prompt"]),
        "oc-engine-daily": ("job", ["own_failure", "scheduled_start", "close", "desk_escalate"]),  # [ap:40QKKD] rev 5 §3.1/§5.6
        "oc-mem-claims": ("job", ["own_failure", "notice", "scheduled_start", "close", "desk_escalate"]),  # [ap:40QKKD] rev 5 §3.1/§5.6
        "oc-optimizer": ("job", ["own_failure", "notice", "scheduled_start", "close", "desk_escalate"]),  # [ap:40QKKD] rev 5 §3.1/§5.6
        "oc-engine-alert": ("job", ["own_failure", "notice"]),
        "oc-infra-watch": ("job", ["own_failure", "notice"]),
        "oc-history-sweep": ("job", ["own_failure", "notice", "purge_sweep"]),
        "oc-history-capture": ("job", ["own_failure", "history_capture"]),
        "oc-engine-retention": ("job", ["own_failure", "drop_body"]),
        "oc-archive-daily": ("job", ["own_failure", "notice", "dev_artifacts_clean", "archive_target", "archive_program"]),
        "oc-phone-links": ("job", ["own_failure"]),
        "oc-login-watch": ("job", ["own_failure", "notice", "login_resume", "use_account"]),
        "oc-session-recover": ("job", ["own_failure", "notice", "session_recover", "desk_escalate"]),  # [ap:40QKKD] rev 5 §3.1/§5.6
        "oc-mem-ingest": ("job", ["own_failure"]),
        "usage-db-sample": ("job", ["own_failure"]),
        "usage-db-backup": ("job", ["own_failure"]),
        "oc-payload-proxy": ("job", []),
        "oc-standing-recover": ("job", ["own_failure", "notice", "standing_recover", "close"]),
        "oc-check-in": ("job", ["own_failure", "notice"]),
        "oc-allocator-check-in": ("job", ["own_failure", "notice"]),
        "oc-access-heal": ("job", ["own_failure", "notice", "access_heal"]),
        "oc-workflowy-tab": ("job", ["own_failure", "notice", "workflowy_tab"]),
        "oc-windows-watch": ("job", ["own_failure", "notice"]),
        "oc-manager-app": (
            "app",
            [
                "own_failure", "mail", "close", "seal", "reopen", "pause", "pairing",
                "new_manager", "interrupt", "account_default", "account_switch",
                "login_renewal", "chatgpt_switch", "effort", "resume", "note_writer", "open_neon_gate",
                "desk_escalate",  # [ap:40QKKD] rev 5 §3.1/§5.6
                "away_control",
            ],
        ),
        "oc-opencode-restart": ("job", ["own_failure", "notice", "opencode_restart"]),
        "wsl-backup-15m": ("job", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-1h": ("job", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-6h": ("job", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-daily": ("job", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-library": ("job", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-weekly": ("job", ["own_failure", "notice", "backup_deadline"]),
        "oc-census": ("job", ["own_failure", "notice"]),
        "oc-export": ("job", ["own_failure", "notice"]),
        "oc-vitals": ("job", ["own_failure"]),
        "oc-wfsize": ("job", ["own_failure", "notice"]),
        # [ap:40QKKD] rev 5 §3.1/§8.2: oc-lifecycle replaces retired oc-park and oc-seat-cutoff.
        "oc-lifecycle": ("job", ["own_failure", "notice", "lifecycle_reconcile", "lifecycle_stop", "seat_cutoff_replace", "desk_escalate"]),
        "oc-catch-up": ("job", ["own_failure", "scheduled_start", "mail", "away_control"]),
    }
    actors = load_non_session_actors()
    assert len(raw_prod["non_session_actors"]) == 43  # [ap:BIVE2U] rev 8 §5.5
    assert set(actors.keys()) == {f"{u}.service" for u in expected_actors}
    for bare, (kind, acts) in expected_actors.items():
        cg = _make_cgroup(tmp_path, f"0::/system.slice/{bare}.service\n", name=f"cg_{bare}")
        assert attested_unit(cg, ns_link=ns_link, environ={}) == (kind, bare)
        assert actors[f"{bare}.service"]["acts"] == acts

    # Veto-excluded/unlisted units refuse not_attested on production TOML.
    for unlisted in ("opencode", "claude-host", "oc-engine-check", "oc-desk-sweep"):
        cg = _make_cgroup(tmp_path, f"0::/system.slice/{unlisted}.service\n", name=f"cg_unlisted_{unlisted}")
        with pytest.raises(IdentityRefused) as exc_info:
            attested_unit(cg, ns_link=ns_link, environ={})
        assert exc_info.value.code == "not_attested"

    # 3. Missing, unreadable, malformed, or schema-invalid TOML refuses not_attested (never swallowed into empty dict).
    with pytest.raises(IdentityRefused) as exc_info:
        load_non_session_actors(tmp_path / "does-not-exist.toml")
    assert exc_info.value.code == "not_attested"

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[[non_session_actors\nnot valid toml =", encoding="utf-8")
    with pytest.raises(IdentityRefused) as exc_info:
        load_non_session_actors(bad_toml)
    assert exc_info.value.code == "not_attested"

    for idx, broken in enumerate((
        'other_key = 1\n',
        'non_session_actors = "not-a-list"\n',
        '[[non_session_actors]]\nid = "bot:x"\nkind = "bot"\nunit = "x.service"\nacts = ["own_failure"]\n',
        '[[non_session_actors]]\nid = "job:x"\nkind = "job"\nunit = "x.scope"\nacts = ["own_failure"]\n',
        '[[non_session_actors]]\nid = "job:wrong"\nkind = "job"\nunit = "x.service"\nacts = ["own_failure"]\n',
        '[[non_session_actors]]\nid = "job:x"\nkind = "job"\nunit = "x.service"\nacts = "own_failure"\n',
        (
            '[[non_session_actors]]\nid = "job:x"\nkind = "job"\nunit = "x.service"\nacts = ["own_failure"]\n'
            '[[non_session_actors]]\nid = "job:x"\nkind = "job"\nunit = "x.service"\nacts = ["notice"]\n'
        ),
    )):
        p = tmp_path / f"invalid_{idx}.toml"
        p.write_text(broken, encoding="utf-8")
        with pytest.raises(IdentityRefused) as exc_info:
            load_non_session_actors(p)
        assert exc_info.value.code == "not_attested"


def test_user_unit_or_scope_not_attested(tmp_path):
    ns_link = _make_ns_link(tmp_path)
    valid_cg = _make_cgroup(tmp_path, "0::/system.slice/oc-boom.service\n", name="cg_valid")

    # Bad cgroup shapes: user unit, scope, /init.scope, nested slice, empty, hybrid multi-line.
    for idx, content in enumerate((
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/oc-boom.service\n",
        "0::/system.slice/oc-boom.scope\n",
        "0::/init.scope\n",
        "0::/system.slice/nested/oc-boom.service\n",
        "",
        "1:name=systemd:/system.slice/oc-boom.service\n0::/system.slice/oc-boom.service\n",
        "0::/system.slice/oc-boom.service\n0::/system.slice/oc-boom.service\n",
    )):
        cg = _make_cgroup(tmp_path, content, name=f"cg_bad_{idx}")
        with pytest.raises(IdentityRefused) as exc_info:
            attested_unit(cg, ns_link=ns_link, environ={})
        assert exc_info.value.code == "not_attested"

    # Non-initial cgroup namespace refused.
    other_ns = _make_ns_link(tmp_path, target="cgroup:[4026539999]", name="ns_other")
    with pytest.raises(IdentityRefused) as exc_info:
        attested_unit(valid_cg, ns_link=other_ns, environ={})
    assert exc_info.value.code == "not_attested"

    # OSError on ns_link or cgroup_file, or non-UTF-8 bytes in cgroup_file -> not_attested.
    with pytest.raises(IdentityRefused) as exc_info:
        attested_unit(valid_cg, ns_link=tmp_path / "missing_ns", environ={})
    assert exc_info.value.code == "not_attested"

    with pytest.raises(IdentityRefused) as exc_info:
        attested_unit(tmp_path / "missing_cgroup", ns_link=ns_link, environ={})
    assert exc_info.value.code == "not_attested"

    bad_bytes = tmp_path / "bad_bytes_cg"
    bad_bytes.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(IdentityRefused) as exc_info:
        attested_unit(bad_bytes, ns_link=ns_link, environ={})
    assert exc_info.value.code == "not_attested"

    # Any non-empty session identity beside a listed unit -> not_attested; whitespace-only is ignored.
    for var in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        with pytest.raises(IdentityRefused) as exc_info:
            attested_unit(valid_cg, ns_link=ns_link, environ={var: "ses-123"})
        assert exc_info.value.code == "not_attested"
    assert attested_unit(
        valid_cg,
        ns_link=ns_link,
        environ={"CC_CONTEXT_EXECUTION_ID": "   ", "OPENCODE_SESSION_ID": ""},
    ) == ("job", "oc-boom")


def test_exactly_one_identity():
    # Zero non-empty vars -> no_identity (including whitespace-only values).
    for env in (
        {},
        {"CC_CONTEXT_EXECUTION_ID": "", "AGY_CONTEXT_EXECUTION_ID": "   ", "OPENCODE_SESSION_ID": "\t\n"},
    ):
        with pytest.raises(IdentityRefused) as exc_info:
            session_identity(env)
        assert exc_info.value.code == "no_identity"

    # Exactly one non-empty var -> stripped value (other vars blank/whitespace ignored).
    assert session_identity({"CC_CONTEXT_EXECUTION_ID": " cc-123 "}) == "cc-123"
    assert session_identity({
        "CC_CONTEXT_EXECUTION_ID": "  ",
        "AGY_CONTEXT_EXECUTION_ID": "agy-456",
        "OPENCODE_SESSION_ID": "",
    }) == "agy-456"
    assert session_identity({"OPENCODE_SESSION_ID": "ses_789\n"}) == "ses_789"

    # Two or three non-empty vars -> several_identities naming every env var found.
    pairs = (
        ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID"),
        ("CC_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"),
        ("AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"),
    )
    for k1, k2 in pairs:
        with pytest.raises(IdentityRefused) as exc_info:
            session_identity({k1: "id-1", k2: "id-2"})
        assert exc_info.value.code == "several_identities"
        assert k1 in str(exc_info.value) and k2 in str(exc_info.value)

    with pytest.raises(IdentityRefused) as exc_info:
        session_identity({
            "CC_CONTEXT_EXECUTION_ID": "cc-1",
            "AGY_CONTEXT_EXECUTION_ID": "agy-2",
            "OPENCODE_SESSION_ID": "ses_3",
        })
    assert exc_info.value.code == "several_identities"
    for key in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        assert key in str(exc_info.value)


def test_load_extension_fillers_builds_bound_registry_and_rejects_broken_declared_filler(tmp_path, monkeypatch):
    # Zero bypass parameters on load_extension_fillers() and BoundFillerContext.return_waiting.
    assert inspect.signature(load_extension_fillers).parameters == {}
    rw_params = set(inspect.signature(BoundFillerContext.return_waiting).parameters.keys())
    assert rw_params == {"self", "tx", "key", "why"}
    assert not ({"piece", "config_path", "extensions"} & rw_params)

    # Production config/field_ownership.toml registers F6 (desk: X8/X14/X18), F2 (purge: X12),
    # F5 (supervision: X1/X2/X3/X5/X7/X13/X19/X20/X22), F1 (login: X1/X3/X4/X13/X15), F4 (app: X14),
    # F8 (operations: X1/X5/X7/X21), and F3 (alloc: X1/X7) ([ap:40QKKD] rev 5 §5.5/§8.1).
    prod_exts = load_extension_fillers()
    assert isinstance(prod_exts, CoreExtensions)
    assert prod_exts.pieces == frozenset({"F1", "F2", "F3", "F4", "F5", "F6", "F8"})
    assert {p for p, _ in prod_exts.hooks_for("X1")} == {"F1", "F3", "F5", "F8"}
    assert {p for p, _ in prod_exts.hooks_for("X2")} == {"F5"}
    assert {p for p, _ in prod_exts.hooks_for("X3")} == {"F5"}  # [ap:DDYLG4] rev 3: F1 X3 deleted
    assert {p for p, _ in prod_exts.hooks_for("X4")} == {"F1"}
    assert {p for p, _ in prod_exts.hooks_for("X5")} == {"F5", "F8"}
    assert {p for p, _ in prod_exts.hooks_for("X6")} == set()  # [ap:40QKKD] rev 5 §5.5/§8.1: X6 deleted
    assert {p for p, _ in prod_exts.hooks_for("X7")} == {"F3", "F5", "F8"}  # [ap:40QKKD] rev 5 §5.5: F5 X7 seal retire
    assert {p for p, _ in prod_exts.hooks_for("X8")} == {"F6"}
    assert {p for p, _ in prod_exts.hooks_for("X12")} == {"F2"}
    assert {p for p, _ in prod_exts.hooks_for("X13")} == {"F1", "F5"}
    assert {p for p, _ in prod_exts.hooks_for("X14")} == {"F4", "F6"}
    assert {p for p, _ in prod_exts.hooks_for("X15")} == set()  # [ap:DDYLG4] rev 3: F1 X15 deleted
    assert {p for p, _ in prod_exts.hooks_for("X18")} == {"F6"}
    assert {p for p, _ in prod_exts.hooks_for("X19")} == {"F5"}
    assert {p for p, _ in prod_exts.hooks_for("X20")} == {"F5"}
    assert {p for p, _ in prod_exts.hooks_for("X21")} == {"F8"}
    assert {p for p, _ in prod_exts.hooks_for("X22")} == {"F5"}  # [ap:40QKKD] rev 5 §5.5: F5 X22 act-stop retire
    assert seal_write_modules() == ("alloc", "operations", "state", "supervision")  # [ap:40QKKD] rev 5 §5.5: X7+X22 drops purge
    assert callable(require_executable_filler("F1", "X1"))
    assert callable(require_executable_filler("F3", "X1"))
    assert callable(require_executable_filler("F3", "X7"))
    assert callable(require_executable_filler("F4", "X14"))
    assert callable(require_executable_filler("F8", "X7"))
    with pytest.raises(StateRefused) as exc_info:
        require_executable_filler("F9", "X7")
    assert exc_info.value.code == "required_piece_missing:F9"

    # Dynamic module providing test filler factories.
    mod_name = "_test_2c_filler_mod_unit"
    mod = types.ModuleType(mod_name)

    def make_f1(ctx):
        return {
            "X1": lambda tx, **kw: ("f1_x1", ctx.piece, kw),
            "X3": lambda tx, **kw: ("f1_x3", ctx.piece, kw),
            "X15": lambda tx, **kw: ("f1_x15", ctx.piece, kw),
        }

    def make_f3(ctx):
        return {"X7": lambda tx, **kw: ("f3_x7", ctx.piece, kw)}

    def make_f5(ctx):
        return {"X5": lambda tx, **kw: ("f5_x5", ctx.piece, ctx.key_prefixes, kw)}

    def make_extra(ctx):
        return {"X1": lambda tx, **kw: None, "X2": lambda tx, **kw: None}

    def make_non_callable(ctx):
        return {"X5": "not-callable"}

    def make_raising(ctx):
        raise RuntimeError("boom in factory")

    mod.make_f1 = make_f1
    mod.make_f3 = make_f3
    mod.make_f5 = make_f5
    mod.make_extra = make_extra
    mod.make_non_callable = make_non_callable
    mod.make_raising = make_raising
    monkeypatch.setitem(sys.modules, mod_name, mod)

    # Valid TOML builds immutable CoreExtensions preserving non-2c interfaces (X3), X18-X21, 5 filler store_modules, and key prefixes.
    assert {"X18", "X19", "X20", "X21"} <= VALID_EXTENSION_INTERFACES
    assert "X11" not in VALID_EXTENSION_INTERFACES
    assert VALID_FILLER_STORE_MODULES == frozenset({"alloc", "desk", "purge", "supervision", "operations"})
    mod.make_f8 = lambda ctx: {
        "X21": lambda tx, **kw: None,
    }
    mod.make_f6 = lambda ctx: {"X18": lambda tx, **kw: None}
    mod.make_f2 = lambda ctx: {"X12": lambda tx, **kw: None}
    mod.make_f5_ext = lambda ctx: {
        "X5": lambda tx, **kw: ("f5_x5", ctx.piece, ctx.key_prefixes, kw),
        "X19": lambda tx, **kw: None,
        "X20": lambda tx, **kw: None,
    }
    valid_toml = tmp_path / "valid_fillers.toml"
    valid_toml.write_text(
        f'[[extension_fillers]]\n'
        f'piece = "F1"\n'
        f'factory = "{mod_name}:make_f1"\n'
        f'interfaces = ["X1", "X3", "X15"]\n\n'
        f'[[extension_fillers]]\n'
        f'piece = "F2"\n'
        f'factory = "{mod_name}:make_f2"\n'
        f'interfaces = ["X12"]\n'
        f'store_modules = ["purge"]\n\n'
        f'[[extension_fillers]]\n'
        f'piece = "F3"\n'
        f'factory = "{mod_name}:make_f3"\n'
        f'interfaces = ["X7"]\n'
        f'store_modules = ["alloc"]\n\n'
        f'[[extension_fillers]]\n'
        f'piece = "F5"\n'
        f'factory = "{mod_name}:make_f5_ext"\n'
        f'interfaces = ["X5", "X19", "X20"]\n'
        f'store_modules = ["supervision"]\n\n'
        f'[[extension_fillers]]\n'
        f'piece = "F6"\n'
        f'factory = "{mod_name}:make_f6"\n'
        f'interfaces = ["X18"]\n'
        f'store_modules = ["desk"]\n\n'
        f'[[extension_fillers]]\n'
        f'piece = "F8"\n'
        f'factory = "{mod_name}:make_f8"\n'
        f'interfaces = ["X21"]\n'
        f'store_modules = ["operations"]\n\n'
        f'[[message_key_families]]\n'
        f'piece = "F5"\n'
        f'prefixes = ["deadline:"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", valid_toml)
    exts = load_extension_fillers()
    assert exts.pieces == frozenset({"F1", "F2", "F3", "F5", "F6", "F8"})
    assert exts.get_hook("F1", "X3") is not None
    assert exts.get_hook("F6", "X18") is not None
    assert exts.get_hook("F5", "X19") is not None
    assert exts.get_hook("F5", "X20") is not None
    assert exts.get_hook("F8", "X21") is not None
    assert exts.store_modules_for("F2", "X12") == frozenset({"purge"})
    assert exts.store_modules_for("F5", "X19") == frozenset({"supervision"})
    assert exts.store_modules_for("F8", "X21") == frozenset({"operations"})
    assert len(exts.hooks_for("X1")) == 1
    assert exts.store_modules_for("F3", "X7") == frozenset({"alloc"})
    assert exts.context_for("F5").key_prefixes == ("deadline:",)
    assert seal_write_modules() == ("alloc", "state")
    assert callable(require_executable_filler("F1", "X1"))
    assert callable(require_executable_filler("F1", "X15"))
    with pytest.raises(AttributeError):
        exts.pieces = frozenset()  # type: ignore[misc]
    with pytest.raises(AttributeError):
        exts.context_for("F5")._piece = "F9"  # type: ignore[misc]

    # F1 declared for X3 only -> missing X1 refuses required_piece_missing:F1.
    f1_wrong_iface = tmp_path / "f1_wrong_iface.toml"
    f1_wrong_iface.write_text(
        f'message_key_families = []\n'
        f'[[extension_fillers]]\n'
        f'piece = "F1"\n'
        f'factory = "{mod_name}:make_f3"\n'
        f'interfaces = ["X7"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", f1_wrong_iface)
    with pytest.raises(StateRefused) as exc_info:
        require_executable_filler("F1", "X1")
    assert exc_info.value.code == "required_piece_missing:F1"

    # F1 declared with broken factory -> load_extension_fillers raises FillerLoadError(piece="F1"),
    # and require_executable_filler("F1", "X1") translates to required_piece_missing:F1.
    f1_broken = tmp_path / "f1_broken.toml"
    f1_broken.write_text(
        'message_key_families = []\n'
        '[[extension_fillers]]\n'
        'piece = "F1"\n'
        'factory = "no_such_module_xyz:build"\n'
        'interfaces = ["X1"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", f1_broken)
    with pytest.raises(FillerLoadError) as f_exc:
        load_extension_fillers()
    assert f_exc.value.piece == "F1"
    with pytest.raises(StateRefused) as req_exc:
        require_executable_filler("F1", "X1")
    assert req_exc.value.code == "required_piece_missing:F1"

    # Broken optional filler F5 fails loudly AND is NOT masked as required_piece_missing:F1.
    f5_broken = tmp_path / "f5_broken.toml"
    f5_broken.write_text(
        f'message_key_families = []\n'
        f'[[extension_fillers]]\n'
        f'piece = "F5"\n'
        f'factory = "{mod_name}:make_raising"\n'
        f'interfaces = ["X5"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", f5_broken)
    with pytest.raises(FillerLoadError) as opt_exc:
        require_executable_filler("F1", "X1")
    assert opt_exc.value.piece == "F5"
    assert opt_exc.value.code == "filler_load_failed"

    # Schema & validation errors all raise FillerLoadError loudly.
    bad_configs = [
        'extension_fillers = []\n',  # missing message_key_families
        'message_key_families = []\n',  # missing extension_fillers
        'extension_fillers = []\n[[message_key_families]]\npiece = "F5"\nprefixes = ["deadline:"]\n',  # orphan piece
        (
            f'message_key_families = []\n[[extension_fillers]]\npiece = "F1"\n'
            f'factory = "{mod_name}:make_extra"\ninterfaces = ["X1"]\n'
        ),  # unexpected extra key X2
        (
            f'message_key_families = []\n[[extension_fillers]]\npiece = "F5"\n'
            f'factory = "{mod_name}:make_non_callable"\ninterfaces = ["X5"]\n'
        ),  # non-callable hook
        (
            f'message_key_families = []\n[[extension_fillers]]\npiece = "F3"\n'
            f'factory = "{mod_name}:make_f3"\ninterfaces = ["X7"]\nstore_modules = ["state"]\n'
        ),  # invalid store_modules
        (
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n'
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:make_f3"\ninterfaces = ["X7"]\n'
            f'[[message_key_families]]\npiece = "F5"\nprefixes = ["shared:"]\n'
            f'[[message_key_families]]\npiece = "F3"\nprefixes = ["shared:"]\n'
        ),  # duplicate prefix across pieces
    ]
    for idx, content in enumerate(bad_configs):
        cfg = tmp_path / f"bad_filler_{idx}.toml"
        cfg.write_text(content, encoding="utf-8")
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
        with pytest.raises(FillerLoadError):
            load_extension_fillers()

    # Missing TOML raises FillerLoadError(piece=None) loudly even through require_executable_filler.
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", tmp_path / "missing.toml")
    with pytest.raises(FillerLoadError) as miss_exc:
        require_executable_filler("F1", "X1")
    assert miss_exc.value.piece is None

    # Every 2c public core writer in programs/sessions/messages forbids bypass/path parameters.
    forbidden = {"extensions", "piece", "config_path", "cgroup_file", "ns_link", "process_reader"}
    for mod_obj in (programs, sessions, messages):
        for name, fn in inspect.getmembers(mod_obj, inspect.isfunction):
            if name.startswith("_") or fn.__module__ != mod_obj.__name__:
                continue
            params = set(inspect.signature(fn).parameters.keys())
            assert not (forbidden & params), f"{mod_obj.__name__}.{name} exposes forbidden params {forbidden & params}"


def _open_state_store() -> Store:
    store = Store.memory()
    schema.ensure(store)
    return store


def _seed_session(
    tx,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    generation: int | None = 1,
    binding_secret: str | None = "secret-tok",
    # [ap:40QKKD] rev 5 §2.1: live_state and stop_act_generation replace retired close_requested_at.
    live_state: str = "running",
    stop_act_generation: int | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
) -> None:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest() if binding_secret else None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            NULL, NULL, NULL, NULL,
            ?, NULL, NULL, ?, ?,
            NULL, NULL, ?, NULL, ?, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            100.0, NULL, ?, ?,
            NULL, 'freestanding', NULL, ?, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (
            sid,
            engine,
            role,
            generation,
            "boot-1" if engine != "opencode" else None,
            binding_sha,
            seat,
            holds_seat,
            live_state,
            stop_act_generation,
            "/tmp/run" if engine != "opencode" else None,
        ),
    )


def test_generation_and_binding_checked():
    store = _open_state_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-1", engine="claude", generation=2, binding_secret="cc-secret")
            _seed_session(tx, "agy-1", engine="antigravity", generation=3, binding_secret="agy-secret")
            _seed_session(tx, "ses_1", engine="opencode", generation=None, binding_secret=None)

            # Claude exact match succeeds (positional-or-keyword env supported).
            ok_cc = sessions.check_caller(
                tx,
                "cc-1",
                {"CC_CONTEXT_EXECUTION_ID": "cc-1", "CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "cc-secret"},
            )
            assert ok_cc["id"] == "cc-1"

            # Stale generation on Claude refuses stale_generation.
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(
                    tx,
                    "cc-1",
                    {"CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "cc-secret"},
                )
            assert exc_info.value.code == "stale_generation"

            # Wrong or missing binding on Claude refuses binding_mismatch.
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(
                    tx,
                    "cc-1",
                    {"CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "wrong"},
                )
            assert exc_info.value.code == "binding_mismatch"

            # Neon exact match succeeds; stale generation and binding mismatch refuse.
            ok_agy = sessions.check_caller(
                tx,
                env={"AGY_CONTEXT_EXECUTION_ID": "agy-1", "AGY_CONTEXT_GENERATION": "3", "AGY_CONTEXT_BINDING": "agy-secret"},
            )
            assert ok_agy["id"] == "agy-1"
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(tx, "agy-1", {"AGY_CONTEXT_GENERATION": "2", "AGY_CONTEXT_BINDING": "agy-secret"})
            assert exc_info.value.code == "stale_generation"
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(tx, "agy-1", {"AGY_CONTEXT_GENERATION": "3", "AGY_CONTEXT_BINDING": ""})
            assert exc_info.value.code == "binding_mismatch"

            # OpenCode checks no generation/binding; disagrees with mismatched env var -> identity_mismatch.
            assert sessions.check_caller(tx, "ses_1", {"OPENCODE_SESSION_ID": "ses_1"})["id"] == "ses_1"
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(tx, "ses_1", {"OPENCODE_SESSION_ID": "ses_other"})
            assert exc_info.value.code == "identity_mismatch"
    finally:
        store.close()


def test_stopped_caller_admitted_with_matching_generation_and_binding():
    """[ap:40QKKD] rev 5 §2.1/§8.1: check_caller retired close_requested/parked refusals; a stopped session with matching generation & binding still attests."""
    store = _open_state_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx, "cc-stopped", engine="claude", generation=1, binding_secret="s",
                live_state="stopped", stop_act_generation=1,
            )
            row = sessions.check_caller(
                tx,
                "cc-stopped",
                {"CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "s"},
            )
            assert row["id"] == "cc-stopped"
            assert row["live_state"] == "stopped"
            # Stale generation on the stopped row still refuses stale_generation.
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(
                    tx,
                    "cc-stopped",
                    {"CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "s"},
                )
            assert exc_info.value.code == "stale_generation"
    finally:
        store.close()


def test_no_session_row_refused():
    store = _open_state_store()
    try:
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(tx, "cc-missing", {})
            assert exc_info.value.code == "no_session_row"
            with pytest.raises(StateRefused) as exc_info:
                sessions.check_caller(tx, env={"OPENCODE_SESSION_ID": "ses_missing"})
            assert exc_info.value.code == "no_session_row"
    finally:
        store.close()


def test_holds_read_inside_write_transaction():
    store = _open_state_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", engine="opencode", role="manager", generation=None, binding_secret=None, seat="role:primary", holds_seat=1)
            _seed_session(tx, "ses_other", engine="opencode", role="manager", generation=None, binding_secret=None, seat="role:primary", holds_seat=0)
            assert sessions.holds(tx, "ses_mgr", "role:primary") is True
            assert sessions.holds(tx, "ses_other", "role:primary") is False
            assert sessions.holds(tx, "ses_mgr", "role:desk") is False
            # Swap inside same tx -> holds immediately reflects live tx state.
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_mgr'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'ses_other'")
            assert sessions.holds(tx, "ses_mgr", "role:primary") is False
            assert sessions.holds(tx, "ses_other", "role:primary") is True
    finally:
        store.close()
