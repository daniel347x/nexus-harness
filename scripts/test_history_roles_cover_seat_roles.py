"""Every seat role the engine can start maps to an archive role, so History capture never fails on a live
session's role (it did on 438-a, the first manager_sub after C7: "unknown archive role: 'manager_sub'")."""
import oc_history
import seat_roles
import pytest


def test_every_seat_role_normalizes_to_an_archive_role():
    for role in sorted(seat_roles.all_seat_roles()):
        archived, legacy = oc_history.normalize_role(role)
        assert archived in oc_history.ARCHIVE_ROLES and legacy is None, role


def test_a_sub_session_archives_as_a_manager():
    assert oc_history.normalize_role("manager_sub") == ("manager", None)


@pytest.mark.parametrize("migration", (False, True))
def test_catch_up_archives_as_a_worker_without_a_new_category(migration):
    assert "catch-up" not in oc_history.ARCHIVE_ROLES
    assert oc_history.normalize_role("catch-up", migration=migration) == ("worker", None)
