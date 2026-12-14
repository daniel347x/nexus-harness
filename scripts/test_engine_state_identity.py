"""P1.2 tests for I-3 (scripts/engine/identity.py) and I-13 (config/field_ownership.toml)."""
from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from engine.identity import (
    DEFAULT_OWNERSHIP_CONFIG,
    INIT_CGROUP_NS,
    IdentityRefused,
    attested_unit,
    load_non_session_actors,
    session_identity,
)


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

    # 2. Production config/field_ownership.toml lists the exact 9 passing B4 job units (and excludes app:oc-manager-app per CQ-1=(a)).
    raw_prod = tomllib.load(DEFAULT_OWNERSHIP_CONFIG.open("rb"))
    expected_jobs = {
        "oc-boom": ["own_failure", "notice"],
        "oc-allocator-loop": ["own_failure"],
        "oc-memory-cap-watch": ["own_failure", "notice"],
        "oc-tripwire": ["own_failure", "notice"],
        "usage-db-build": ["own_failure", "notice"],
        "oc-upgrade-watch": ["own_failure", "notice"],
        "oc-base-warm": ["own_failure", "warm_prompt"],
        "oc-engine-daily": ["own_failure", "scheduled_start"],
        "oc-mem-claims": ["own_failure", "scheduled_start"],
    }
    actors = load_non_session_actors()
    assert len(raw_prod["non_session_actors"]) == 9
    assert set(actors.keys()) == {f"{u}.service" for u in expected_jobs}
    for bare, acts in expected_jobs.items():
        cg = _make_cgroup(tmp_path, f"0::/system.slice/{bare}.service\n", name=f"cg_{bare}")
        assert attested_unit(cg, ns_link=ns_link, environ={}) == ("job", bare)
        assert actors[f"{bare}.service"]["acts"] == acts

    # app:oc-manager-app and veto-excluded/unlisted units refuse not_attested on production TOML.
    for unlisted in ("oc-manager-app", "opencode", "claude-host", "oc-engine-check", "oc-payload-proxy", "oc-desk-sweep"):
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
