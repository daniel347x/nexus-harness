"""Unit 6 6i: exact declared background_seat_policy over config/allocator-providers.json."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import allocator_providers  # noqa: E402
import background_seat_policy as policy  # noqa: E402
from background_seat_policy import BackgroundSeatError, Classification  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_backend  # noqa: E402

PROVIDERS_PATH = REPO / "config" / "allocator-providers.json"


def test_neon_refused_for_background_role_by_backend_for():
    """RB-3 backend_for resolves Antigravity; check_launch refuses background work on antigravity and admits foreground."""
    neon_backend = oc_backend.backend_for("antigravity/gemini-4-neon", announce=False)
    assert neon_backend == "antigravity"

    for own in (
        Classification(standing_role="role:inbox", launcher="oc_standing.start"),
        Classification(standing_role="role:allocator", launcher="oc_standing.start"),
        Classification(row="MGR_TOOL", launcher="oc_seat.quick"),
        Classification(row="MGR_TOOL.finder", launcher="oc_view.find"),
        Classification(row="MGR_TOOL.inbox", launcher="oc_seat.quick"),
        Classification(launcher="oc_view.find"),
        Classification(launcher="oc_view.helper"),
        Classification(launcher="oc_view.sealed"),
        Classification(launcher="oc_usage_grok.refresh"),
        Classification(launcher="memory.claim-writer"),
    ):
        with pytest.raises(BackgroundSeatError) as exc:
            policy.check_launch(backend=neon_backend, own=own)
        assert exc.value.code == "neon_forbidden_for_background"
        assert policy.check_launch(backend="claude", own=own) == "background"
        assert policy.check_launch(backend="opencode", own=own) == "background"

    for own in (
        Classification(standing_role="role:primary", launcher="oc_seat.quick"),
        Classification(standing_role="role:primary", row="MANAGER", launcher="oc_standing.start"),
        Classification(standing_role="role:desk", row="MGR_TOOL.desk", launcher="oc_standing.start"),
        Classification(standing_role="role:desk", row="MGR_TOOL.desk", launcher="oc_standing.adopt"),
        Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
        Classification(row="MGR_TOOL.desk", launcher="memory.desk"),
        Classification(row="MGR_TOOL.desk_report", launcher="oc_desk.explain"),
        Classification(row="MGR_TOOL.desk_report", launcher="memory.desk_report"),
        Classification(row="MGR_TOOL.desk", launcher="oc_desk.grill"),
        Classification(row="MGR_TOOL.desk", launcher="memory.proxy"),
        Classification(row="IMPL.primary", launcher="oc_seat.quick"),
        Classification(row="MGR_TOOL.boom", launcher="oc_view.research"),
        Classification(row="MGR_TOOL.boom", launcher="oc_view.answer"),
        Classification(row="ANALYST.wallclock", launcher="oc_optimizer.fleet"),
        Classification(row="ANALYST.tower", launcher="oc_seat.dispatch"),
        Classification(row="CONDUCTOR", launcher="oc_launch.birth"),
    ):
        assert policy.check_launch(backend=neon_backend, own=own) == "foreground"


def test_no_second_engine_reader():
    """background_seat_policy carries zero engine/catalog/stamp imports, zero heuristics, and deletes legacy symbols."""
    src = (HERE / "background_seat_policy.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for forbidden_mod in ("agent_catalog", "oc_backend", "oc_stamp"):
        assert forbidden_mod not in imported, f"unexpected import {forbidden_mod}"
    for deleted in ("BACKGROUND_ROLES", "is_neon", "check_record"):
        assert not hasattr(policy, deleted), f"deleted symbol {deleted} still present"
    assert "startswith" not in src


def test_non_mgr_tool_background_row_refused_on_neon(tmp_path):
    """Manager VETO: declared background_work.rows entries not starting with MGR_TOOL. are refused on Neon."""
    with pytest.raises(BackgroundSeatError) as exc:
        policy.check_launch(
            backend="antigravity",
            own=Classification(row="HELPER.Manager tools and relays", launcher="oc_seat.quick"),
        )
    assert exc.value.code == "neon_forbidden_for_background"

    # Any newly declared non-MGR_TOOL row mapped to true in background_work.rows is refused on Neon too.
    data = json.loads(PROVIDERS_PATH.read_text(encoding="utf-8"))
    data["background_work"]["rows"]["CUSTOM.background_audit"] = True
    cfg = tmp_path / "allocator-providers.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(BackgroundSeatError) as exc2:
        policy.check_launch(
            backend="antigravity",
            own=Classification(row="CUSTOM.background_audit", launcher="oc_seat.quick"),
            path=cfg,
        )
    assert exc2.value.code == "neon_forbidden_for_background"


def test_undeclared_standing_role_row_or_launcher_refuses_without_short_circuit():
    """Every supplied identifier is validated even when an earlier identifier already marks background work."""
    # Valid background standing_role + undeclared row -> must still raise undeclared_background_row.
    with pytest.raises(BackgroundSeatError) as exc1:
        policy.background_role(standing_role="role:allocator", row="NO_SUCH.row", launcher="oc_standing.start")
    assert exc1.value.code == "undeclared_background_row"

    # Valid background row + undeclared launcher -> must still raise undeclared_background_launcher.
    with pytest.raises(BackgroundSeatError) as exc2:
        policy.background_role(row="MGR_TOOL.finder", launcher="undeclared.launcher")
    assert exc2.value.code == "undeclared_background_launcher"

    # Valid background launcher + undeclared standing_role -> must still raise undeclared_standing_role.
    with pytest.raises(BackgroundSeatError) as exc3:
        policy.classify(Classification(standing_role="allocator", launcher="oc_view.find"))
    assert exc3.value.code == "undeclared_standing_role"

    # Valid background own + undeclared parent/source -> must still raise without short-circuiting.
    with pytest.raises(BackgroundSeatError) as exc4:
        policy.neon_allowed(
            own=Classification(standing_role="role:allocator", launcher="oc_standing.start"),
            parent_row="BOGUS.parent_row",
        )
    assert exc4.value.code == "undeclared_background_row"

    with pytest.raises(BackgroundSeatError) as exc5:
        policy.neon_allowed(
            own=Classification(standing_role="role:allocator", launcher="oc_standing.start"),
            source_seat="bare_bad_seat",
        )
    assert exc5.value.code == "undeclared_standing_role"


def test_all_none_refuses_missing_classification():
    """All-None calls and missing own.launcher refuse missing_background_classification, never defaulting foreground."""
    with pytest.raises(BackgroundSeatError) as exc1:
        policy.background_role()
    assert exc1.value.code == "missing_background_classification"

    with pytest.raises(BackgroundSeatError) as exc2:
        policy.classify(Classification())
    assert exc2.value.code == "missing_background_classification"

    with pytest.raises(BackgroundSeatError) as exc3:
        policy.neon_allowed(own=Classification(row="IMPL.primary", launcher=None))
    assert exc3.value.code == "missing_background_classification"

    with pytest.raises(BackgroundSeatError) as exc4:
        policy.check_launch(backend="claude", own=Classification(standing_role="role:primary", launcher=""))
    assert exc4.value.code == "missing_background_classification"


def test_standing_seat_domain_exact_role_prefix_match():
    """standing_roles uses the exact Design §3.5 'role:*' domain with zero bare-name normalization."""
    assert policy.background_role(standing_role="role:primary") is None
    assert policy.background_role(standing_role="role:inbox") == "role:inbox"
    assert policy.background_role(standing_role="role:desk") is None
    assert policy.background_role(standing_role="role:allocator") == "role:allocator"

    for bare_or_unknown in ("primary", "inbox", "desk", "allocator", "conductor", "watch", "role:watch", "role:"):
        with pytest.raises(BackgroundSeatError) as exc:
            policy.background_role(standing_role=bare_or_unknown)
        assert exc.value.code == "undeclared_standing_role", bare_or_unknown


def test_background_parent_seat_or_row_blocks_neon_helper():
    """A foreground helper inheriting from a background parent seat or row is refused on Neon."""
    own_helper = Classification(row="HELPER.quick", launcher="oc_seat.quick")

    for parent_kwargs in (
        {"parent_seat": "role:allocator"},
        {"parent_seat": "role:inbox"},
        {"parent_row": "MGR_TOOL.finder"},
        {"parent_row": "MGR_TOOL.allocator"},
    ):
        assert policy.neon_allowed(own=own_helper, **parent_kwargs) is False
        with pytest.raises(BackgroundSeatError) as exc:
            policy.check_launch(backend="antigravity", own=own_helper, **parent_kwargs)
        assert exc.value.code == "neon_forbidden_for_background"

    # Foreground program, primary, or declarative Desk parents admit a Neon helper.
    assert policy.neon_allowed(own=own_helper, parent_seat="program:[ap:PRG001]", parent_row="CONDUCTOR") is True
    assert policy.neon_allowed(own=own_helper, parent_seat="role:primary", parent_row="MANAGER") is True
    assert policy.neon_allowed(own=own_helper, parent_seat="role:desk", parent_row="MGR_TOOL.desk") is True
    assert policy.neon_allowed(own=own_helper, parent_seat="role:desk", parent_row="MGR_TOOL.desk_report") is True
    assert policy.check_launch(
        backend="antigravity",
        own=own_helper,
        parent_seat="role:desk",
        parent_row="MGR_TOOL.desk",
    ) == "foreground"
    assert policy.check_launch(
        backend="antigravity",
        own=own_helper,
        parent_seat="program:[ap:PRG001]",
        parent_row="CONDUCTOR",
    ) == "foreground"


def test_standing_adopt_uses_room_session_engine_not_agent_backend():
    """Standing adoption reads backend from Room.session(S)['engine'], never from an id prefix or agent name."""
    store = Store.memory()
    try:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state with one primary-key read on purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions (id, engine, role, program_kind, holds_seat, covered_seq, close_on_done)
                VALUES
                    ('ses_prefix_but_neon', 'antigravity', 'worker', 'freestanding', 0, 0, 0),
                    ('agy-prefix-but-claude', 'claude', 'worker', 'freestanding', 0, 0, 0)
                """
            )
        room = Room.over(store)
        neon_row = room.session("ses_prefix_but_neon", live=False)["data"]
        claude_row = room.session("agy-prefix-but-claude", live=False)["data"]

        adopt_own = Classification(standing_role="role:allocator", launcher="oc_standing.adopt")
        with pytest.raises(BackgroundSeatError) as exc:
            policy.check_launch(backend=neon_row["engine"], own=adopt_own)
        assert exc.value.code == "neon_forbidden_for_background"

        assert policy.check_launch(backend=claude_row["engine"], own=adopt_own) == "background"
    finally:
        store.close()


def test_not_recorded_parent_admits_neon_child():
    """A carried/unrecorded parent or fork source (seat=None, row=None) admits a foreground Neon child."""
    own_child = Classification(row="IMPL.primary", launcher="oc_seat.quick")
    assert policy.neon_allowed(
        own=own_child,
        parent_seat=None,
        parent_row=None,
        source_seat=None,
        source_row=None,
    ) is True
    assert policy.check_launch(
        backend="antigravity",
        own=own_child,
        parent_seat=None,
        parent_row=None,
        source_seat=None,
        source_row=None,
    ) == "foreground"


def test_resume_is_not_a_birth():
    """A resume continues an already-admitted session: check_record is deleted and resume launchers are foreground."""
    assert not hasattr(policy, "check_record")
    bw = allocator_providers.background_work()
    assert bw["launchers"]["oc_launch.resume"] is False
    assert bw["launchers"]["oc_launch.self_resume"] is False
    assert policy.classify(Classification(launcher="oc_launch.resume")) == "foreground"


def test_background_parent_seat_or_row_refuses_neon_child():
    """A child declaring a foreground row still inherits background status from its one-hop parent seat or row."""
    own_child = Classification(row="IMPL.primary", launcher="oc_seat.quick")
    with pytest.raises(BackgroundSeatError) as exc1:
        policy.check_launch(backend="antigravity", own=own_child, parent_seat="role:inbox")
    assert exc1.value.code == "neon_forbidden_for_background"

    with pytest.raises(BackgroundSeatError) as exc2:
        policy.check_launch(
            backend="antigravity",
            own=own_child,
            parent_row="HELPER.Manager tools and relays",
        )
    assert exc2.value.code == "neon_forbidden_for_background"

    assert policy.check_launch(backend="opencode", own=own_child, parent_seat="role:inbox") == "background"


@pytest.mark.parametrize("backend", ["claude", "opencode", "antigravity"])
def test_undeclared_identifier_refused_on_any_engine(backend):
    """Undeclared standing_role, row, launcher, parent, or source refuses on every engine, not just antigravity."""
    cases = [
        ({"own": Classification(standing_role="inbox", launcher="oc_standing.start")}, "undeclared_standing_role"),
        ({"own": Classification(row="NO_SUCH.row", launcher="oc_seat.quick")}, "undeclared_background_row"),
        ({"own": Classification(launcher="no_such.launcher")}, "undeclared_background_launcher"),
        (
            {"own": Classification(launcher="oc_seat.quick"), "parent_seat": "role:unknown"},
            "undeclared_standing_role",
        ),
        (
            {"own": Classification(launcher="oc_seat.quick"), "parent_row": "UNKNOWN.row"},
            "undeclared_background_row",
        ),
        (
            {"own": Classification(launcher="oc_seat.fork"), "source_seat": "bad_seat"},
            "undeclared_standing_role",
        ),
        (
            {"own": Classification(launcher="oc_seat.fork"), "source_row": "UNKNOWN.row"},
            "undeclared_background_row",
        ),
    ]
    for kwargs, expected_code in cases:
        with pytest.raises(BackgroundSeatError) as exc:
            policy.check_launch(backend=backend, **kwargs)
        assert exc.value.code == expected_code


def test_neon_allowed_is_check_launch_predicate():
    """neon_allowed is check_launch's one predicate: check_launch agrees with it across every combination."""
    samples = [
        {"own": Classification(row="IMPL.primary", launcher="oc_seat.quick")},
        {"own": Classification(row="MGR_TOOL.finder", launcher="oc_view.find")},
        {"own": Classification(row="HELPER.quick", launcher="oc_seat.quick"), "parent_seat": "role:desk"},
        {"own": Classification(row="HELPER.quick", launcher="oc_seat.quick"), "parent_seat": "role:inbox"},
        {"own": Classification(row="HELPER.fork", launcher="oc_seat.fork"), "source_row": "MGR_TOOL.allocator"},
        {"own": Classification(row="MGR_TOOL.boom", launcher="oc_view.answer"), "parent_seat": "role:primary"},
    ]
    for kwargs in samples:
        allowed = policy.neon_allowed(**kwargs)
        if allowed:
            assert policy.check_launch(backend="antigravity", **kwargs) == "foreground"
            assert policy.check_launch(backend="claude", **kwargs) == "foreground"
        else:
            with pytest.raises(BackgroundSeatError) as exc:
                policy.check_launch(backend="antigravity", **kwargs)
            assert exc.value.code == "neon_forbidden_for_background"
            assert policy.check_launch(backend="claude", **kwargs) == "background"


def test_fork_inherits_source_seat_and_row_background():
    """A fork inherits one-hop background status from source_seat and source_row; unrecorded source admits Neon."""
    own_fork = Classification(row="HELPER.fork", launcher="oc_seat.fork")

    assert policy.neon_allowed(own=own_fork, source_seat="role:allocator") is False
    with pytest.raises(BackgroundSeatError) as exc1:
        policy.check_launch(backend="antigravity", own=own_fork, source_seat="role:allocator")
    assert exc1.value.code == "neon_forbidden_for_background"

    assert policy.neon_allowed(own=own_fork, source_row="MGR_TOOL.finder") is False
    with pytest.raises(BackgroundSeatError) as exc2:
        policy.check_launch(backend="antigravity", own=own_fork, source_row="MGR_TOOL.finder")
    assert exc2.value.code == "neon_forbidden_for_background"

    # Foreground or unrecorded fork source admits Neon.
    assert policy.neon_allowed(own=own_fork, source_row="MGR_TOOL.desk_report") is True
    assert policy.neon_allowed(own=own_fork, source_seat="program:[ap:PRG001]", source_row="CONDUCTOR") is True
    assert policy.check_launch(
        backend="antigravity",
        own=own_fork,
        source_seat=None,
        source_row=None,
    ) == "foreground"


def test_declarative_desk_on_neon_admits_desk_and_keeps_other_background_roles_refused():
    """Desk seats (run, report, proxy, explain, grill) are admitted on Neon declaratively in background_work with zero Desk bypass in policy code."""
    # All Desk paths and primary standing paths admit Neon declaratively.
    for kwargs in (
        {"own": Classification(standing_role="role:desk", row="MGR_TOOL.desk", launcher="oc_standing.start")},
        {"own": Classification(standing_role="role:desk", row="MGR_TOOL.desk", launcher="oc_standing.adopt")},
        {
            "own": Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
            "parent_seat": "role:desk",
            "parent_row": "MGR_TOOL.desk",
        },
        {
            "own": Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
            "parent_seat": "role:primary",
            "parent_row": "MANAGER",
        },
        {"own": Classification(row="MGR_TOOL.desk", launcher="memory.desk")},
        {"own": Classification(row="MGR_TOOL.desk_report", launcher="oc_desk.explain")},
        {"own": Classification(row="MGR_TOOL.desk_report", launcher="memory.desk_report")},
        {
            "own": Classification(row="MGR_TOOL.desk", launcher="oc_desk.grill"),
            "parent_seat": "role:desk",
            "parent_row": "MGR_TOOL.desk",
        },
        {"own": Classification(row="MGR_TOOL.desk", launcher="memory.proxy")},
        {"own": Classification(standing_role="role:primary", row="MANAGER", launcher="oc_standing.start")},
        {"own": Classification(standing_role="role:primary", row="MANAGER", launcher="oc_standing.adopt")},
    ):
        assert policy.neon_allowed(**kwargs) is True, kwargs
        assert policy.check_launch(backend="antigravity", **kwargs) == "foreground", kwargs

    # Every unrelated background role, row, launcher, and background-parent helper stays refused on Neon.
    for kwargs in (
        {"own": Classification(standing_role="role:inbox", row="MGR_TOOL.inbox", launcher="oc_standing.start")},
        {"own": Classification(standing_role="role:inbox", row="MGR_TOOL.inbox", launcher="oc_standing.adopt")},
        {"own": Classification(standing_role="role:allocator", row="MGR_TOOL.allocator", launcher="oc_standing.start")},
        {"own": Classification(standing_role="role:allocator", row="MGR_TOOL.allocator", launcher="oc_standing.adopt")},
        {"own": Classification(row="MGR_TOOL", launcher="oc_seat.quick")},
        {"own": Classification(row="MGR_TOOL.inbox", launcher="oc_seat.quick")},
        {"own": Classification(row="MGR_TOOL.allocator", launcher="oc_seat.quick")},
        {"own": Classification(row="MGR_TOOL.finder", launcher="oc_view.find")},
        {"own": Classification(row="MGR_TOOL", launcher="memory.claim-writer")},
        {"own": Classification(row="MGR_TOOL", launcher="memory.engine-daily")},
        {"own": Classification(row="MGR_TOOL.finder", launcher="memory.finder")},
        {"own": Classification(launcher="oc_engine.daily")},
        {"own": Classification(launcher="oc_standing.watch")},
        {
            "own": Classification(row="MGR_TOOL.desk", launcher="oc_desk.run"),
            "parent_seat": "role:inbox",
            "parent_row": "MGR_TOOL.inbox",
        },
        {"own": Classification(row="HELPER.quick", launcher="oc_seat.quick"), "parent_seat": "role:inbox"},
        {"own": Classification(row="HELPER.quick", launcher="oc_seat.quick"), "parent_seat": "role:allocator"},
        {"own": Classification(row="HELPER.quick", launcher="oc_seat.quick"), "parent_row": "MGR_TOOL"},
    ):
        assert policy.neon_allowed(**kwargs) is False, kwargs
        with pytest.raises(BackgroundSeatError) as exc:
            policy.check_launch(backend="antigravity", **kwargs)
        assert exc.value.code == "neon_forbidden_for_background", kwargs

    # Zero hard-coded Desk bypass in scripts/background_seat_policy.py (AST non-docstring string literals).
    src = (HERE / "background_seat_policy.py").read_text(encoding="utf-8")
    assert "memory.desk" not in src
    tree = ast.parse(src)
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstring_nodes.add(id(first.value))
    code_strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_nodes
    ]
    assert not any("desk" in s.lower() for s in code_strings), code_strings
