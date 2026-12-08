"""Shared list-capping helpers (cap_line, cap_list) in oc_common."""
import pytest

from oc_common import cap_line, cap_list


@pytest.mark.parametrize("omitted", [0, -1, -99])
def test_cap_line_returns_none_when_nothing_omitted(omitted):
    assert cap_line(omitted) is None
    assert cap_line(omitted, noun="finished", flag="--all") is None


def test_cap_line_exact_wording():
    assert cap_line(70) == "+70 more · --all"
    assert cap_line(70, noun="finished") == "+70 more finished · --all"
    assert cap_line(70, noun="  finished  ", flag="  --all  ") == "+70 more finished · --all"
    assert cap_line(162, noun="engine watches", flag="--engine") == "+162 more engine watches · --engine"
    assert cap_line(14302, noun="return_clock heartbeats", flag="--verbose") == "+14302 more return_clock heartbeats · --verbose"
    assert cap_line(5, flag="") == "+5 more"
    assert cap_line(5, noun="turns", flag="") == "+5 more turns"


@pytest.mark.parametrize("bad", [True, False])
def test_cap_line_rejects_bool_count(bad):
    with pytest.raises(ValueError, match="bool"):
        cap_line(bad)


def test_cap_list_head_boundary_and_uncapped():
    src = ["a", "b", "c", "d", "e"]
    assert cap_list([], 10) == ([], None)
    assert cap_list([], 0, noun="finished") == ([], None)
    assert cap_list(src, 5) == (src, None)
    assert cap_list(src, 10) == (src, None)
    assert cap_list(src, None) == (src, None)

    shown, more = cap_list(src, 2, noun="programs")
    assert shown == ["a", "b"]
    assert more == "+3 more programs · --all"
    # Returned list is independent of caller's source list.
    shown.append("z")
    assert len(src) == 5


def test_cap_list_tail_keeps_newest_and_limit_zero_hides_all():
    turns = [f"turn {i}" for i in range(10)]
    shown, more = cap_list(turns, 3, tail=True, noun="turns")
    assert shown == ["turn 7", "turn 8", "turn 9"]
    assert more == "+7 more turns · --all"

    # limit=0 collapses the whole group (including tail=True — no Python [-0:] bug).
    assert cap_list(turns, 0, noun="finished") == ([], "+10 more finished · --all")
    assert cap_list(turns, 0, tail=True, noun="turns", flag="--turns 0") == ([], "+10 more turns · --turns 0")


def test_cap_list_accepts_iterables_and_rejects_bad_limits():
    shown, more = cap_list((i * 10 for i in range(6)), 2, flag="--all-programs", noun="smaller/landed")
    assert shown == [0, 10]
    assert more == "+4 more smaller/landed · --all-programs"

    for bad in (-1, -5, True, False):
        with pytest.raises(ValueError, match="limit"):
            cap_list([1, 2, 3], bad)
