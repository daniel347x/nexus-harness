"""S10.2's Desk request/projection/delivery machinery is retired (P3); the Desk database owns it now.

This file once pinned the S10.2 request lifecycle in memory.gitwriter: claim_delivery, the run.json
projections, receipt sync, and the detached deliver unit. All of it is deleted, and
engine.desk.DeliverySeam carries the surviving delivery contract (scripts/test_engine_desk_delivery.py,
scripts/test_desk_d2_acceptance.py). What remains here is the guard that keeps it retired and the
memory writer's post-cutover path fence.
"""
import pytest

import oc_desk
from memory import gitwriter
from memory.gitwriter import MemoryWriter


RETIRED = (
    "claim_delivery", "record_dispatched", "mark_delivered", "mark_uncertain", "advance_delivered",
    "ensure_uncertain_side_effects", "reconcile_delivery", "resolve_delivery", "_spawn_delivery_unit",
    "advance_active", "migrate_unsynced_runs_once", "find_existing_rule", "project_rule_requested",
    "project_to_dan_rule", "project_receipts_committed", "project_rule_delivery",
    "complete_non_delivering_committed", "run_file_lock", "update_run_json", "active_requests_for_run",
)


@pytest.mark.parametrize("name", RETIRED)
def test_retired_desk_request_helpers_are_gone_from_the_memory_writer(name):
    assert not hasattr(gitwriter, name), name
    assert not hasattr(MemoryWriter, name), name


def test_the_memory_writer_keeps_only_the_non_desk_kinds():
    assert gitwriter.VALID_KINDS == ("claim", "horizon", "render_topics", "render_horizon",
                                     "seed", "artifact", "repo_report")
    assert gitwriter.PURE_GIT_KINDS == frozenset(gitwriter.VALID_KINDS)
    assert gitwriter.PURE_GIT_KINDS == frozenset(("claim", "horizon", "render_topics",
                                                  "render_horizon", "seed", "artifact", "repo_report"))


def test_the_cli_carries_no_s10_request_or_projection_helper():
    for name in ("cmd_deliver_request", "deliver_rule_request", "sync_receipts", "project_rule_requested"):
        assert not hasattr(oc_desk, name), name
