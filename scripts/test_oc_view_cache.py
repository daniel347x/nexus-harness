"""Private pure freshness, own-key, answerer preference and durable content tests.

Operational account and run facts remain in Room. Cut selector, delta, gatherer,
thread-memo and cut-blob tests are deleted rather than kept through compatibility APIs.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

import oc_view_cache as vc


NOW = 1_800_000_000.0
OLD = NOW - vc.IDLE_SECONDS - 100
PROGRAM = "01234567-89ab-cdef-0123-456789abcdef"
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": vc.POLICY}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(vc.time, "time", lambda: NOW)


@pytest.fixture
def cache(tmp_path):
    return vc.Cache(PROGRAM, tmp_path / "cache", tmp_path / "scratch")


def account(*, at=NOW - vc.HOUR, configuration=None, text="FOR\n\nThe story so far.\n\nSTATUS\nReady.", **extra):
    config = deepcopy(CONFIG if configuration is None else configuration)
    return {
        "program": PROGRAM,
        "account": {"status": "ready", "text": text, "at": at, "model": config.get("model"),
                    "effort": config.get("effort"), "seconds": 3.5, "usage": {"input": 123}},
        "configuration": config, **extra,
    }


def test_exact_unicode_hint_identity_and_fixed_utf8_key():
    hint = '  Why\nNow: unchanged\u2028\u2029 café 雪 "quoted"  '
    assert vc.effective_hint(hint) == hint
    expected = hashlib.sha256(json.dumps(
        [PROGRAM, hint], ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    assert vc.account_key(PROGRAM, hint) == expected
    assert len(expected) == 64
    assert vc.account_key(PROGRAM, hint) != vc.account_key(PROGRAM, hint.strip())
    assert vc.account_key(PROGRAM, "Question") != vc.account_key(PROGRAM, "question")
    assert vc.account_key(PROGRAM, "a b") != vc.account_key(PROGRAM, "a  b")


def test_hint_forms_normalize_to_one_key():
    """Inline, file and stdin questions share LF normalization without collapsing internal spaces."""
    inline = "What needs my decision?\nAnd why?"
    for variant in (inline + "\n", inline + "\r\n", inline + "\n\n", "What needs my decision?\r\nAnd why?\r\n"):
        assert vc.normalize_hint(variant) == inline
        assert vc.account_key(PROGRAM, variant) == vc.account_key(PROGRAM, inline)
    assert vc.normalize_hint("  spaced  ") == "  spaced  "


@pytest.mark.parametrize("hint", [None, "", " \t\n\r", "\u2028\u2029"])
def test_effectively_unhinted_keys_share_identity(hint):
    assert vc.effective_hint(hint) is None
    assert vc.account_key(PROGRAM, hint) == vc.account_key(PROGRAM, None)


def test_default_roots_and_program_directory(monkeypatch, tmp_path):
    assert vc.ROOT == Path.home() / ".local/state/opencode-companion/view-summaries/v2"
    assert vc.SCRATCH == Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
    monkeypatch.setattr(vc, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(vc, "SCRATCH", tmp_path / "scratch")
    store = vc.Cache(PROGRAM)
    assert store.directory == tmp_path / "cache" / PROGRAM
    assert store.question_path("run-one") == store.directory / "questions/run-one.json"
    with pytest.raises(ValueError):
        store.question_path("a/b")


def test_opus_estimate_is_characters_over_two_point_two():
    assert vc.opus_tokens("x" * 2200) == 1000 and vc.opus_tokens(3_552_238) == 1_614_654


@pytest.mark.parametrize("age", [0, 100, vc.HOUR - 0.001])
def test_compatible_account_waits_inside_successful_hour(age):
    entry = account(at=NOW - age)
    result = vc.choose_action(entry, CONFIG, now=NOW)
    assert result["kind"] is None
    assert result["nextAutomaticAt"] == entry["account"]["at"] + vc.HOUR


@pytest.mark.parametrize("age", [vc.HOUR, 2 * vc.HOUR, vc.DAY * 10])
def test_expired_account_requests_full_without_a_record_scan(age):
    entry = account(at=NOW - age)
    before = deepcopy(entry)
    assert vc.choose_action(entry, CONFIG, now=NOW)["kind"] == "full"
    assert entry == before


def test_missing_or_incompatible_account_requests_full():
    for entry in (None, {}, {"attempt": {"state": "failed", "at": NOW - vc.HOUR}},
                  account(at=NOW, configuration={**CONFIG, "model": "another-model"}),
                  account(at=NOW, configuration={**CONFIG, "effort": "medium"})):
        assert vc.choose_action(entry, CONFIG, now=NOW)["kind"] == "full"


@pytest.mark.parametrize("state,quota", [("failed", False), ("refused", True), ("quota-refused", False)])
@pytest.mark.parametrize("cold", [False, True])
def test_failed_attempt_hour_precedes_missing_or_changed_configuration(state, quota, cold):
    entry = {} if cold else account(at=OLD)
    entry["attempt"] = {"state": state, "at": NOW - 100, "nextAutomaticAt": NOW + 3500,
                        "error": "The last attempt failed.", "quotaRefused": quota}
    before = deepcopy(entry)
    result = vc.choose_action(entry, {**CONFIG, "model": "new-model"}, now=NOW)
    assert result["kind"] is None and result["nextAutomaticAt"] == NOW + 3500
    assert entry == before


@pytest.mark.parametrize("cold", [False, True])
def test_explicit_refresh_overrides_failed_hour(cold):
    entry = {} if cold else account(at=NOW)
    entry["attempt"] = {"state": "failed", "at": NOW, "quotaRefused": True}
    result = vc.choose_action(entry, CONFIG, refresh=True, now=NOW)
    assert result["kind"] == "full" and result["nextAutomaticAt"] is None


def test_failed_hour_boundary_allows_retry_without_moving_successful_state():
    entry = account(at=NOW - 7200)
    entry["attempt"] = {"state": "failed", "at": NOW - vc.HOUR}
    before = deepcopy(entry)
    assert vc.choose_action(entry, CONFIG, now=NOW)["kind"] == "full"
    assert entry == before
    assert vc.choose_action({"attempt": entry["attempt"]}, CONFIG, now=NOW)["kind"] == "full"


def test_choose_action_honors_explicit_none_next_automatic_at():
    entry = account(at=OLD)
    entry["attempt"] = {"state": "failed", "at": NOW - 10, "nextAutomaticAt": None}
    assert vc.choose_action(entry, CONFIG, now=NOW)["kind"] == "full"
    entry["attempt"] = {"state": "failed", "at": NOW - 10, "nextAutomaticAt": NOW + 3590}
    held = vc.choose_action(entry, CONFIG, now=NOW)
    assert held["kind"] is None and held["nextAutomaticAt"] == NOW + 3590
    assert vc.choose_action(entry, CONFIG, now=NOW + 3590)["kind"] == "full"
    entry["attempt"] = {"state": "failed", "at": NOW - 10}
    held = vc.choose_action(entry, CONFIG, now=NOW)
    assert held["kind"] is None and held["nextAutomaticAt"] == NOW - 10 + vc.HOUR


def test_policy_compatibility_is_real_but_unrelated_head_does_not_split_it():
    assert vc.choose_action(account(at=NOW, configuration={**CONFIG, "policy": "older-policy"}), CONFIG, now=NOW)["kind"] == "full"
    entry = account(at=NOW, configuration={**CONFIG, "head": "old-head"})
    assert vc.choose_action(entry, {**CONFIG, "head": "new-head"}, now=NOW)["kind"] is None


SMALL = {"size": "small", "budget": 60_000, "selection": 48_000, "ceiling": 90_000}
MEDIUM = {"size": "medium", "budget": 150_000, "selection": 120_000, "ceiling": 225_000}
LARGE = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000}


def test_tool_mode_constants():
    assert vc.TOOL_SIZES == {"small": 60_000, "medium": 150_000, "large": 250_000}


@pytest.mark.parametrize("size,numbers,target_1m", [
    ("small", SMALL, 0.24), ("medium", MEDIUM, 0.375), ("large", LARGE, 0.525),
    (None, LARGE, 0.525), (" Medium\n", MEDIUM, 0.375), ("LARGE", LARGE, 0.525),
])
def test_tool_numbers_for_the_three_words_and_the_default(size, numbers, target_1m):
    assert vc.tool_numbers(size) == numbers
    assert vc.tool_numbers(size, window=1_000_000) == {**numbers, "target": target_1m}


@pytest.mark.parametrize("size", ["180K", "180k", "180000", 180_000, " 180K "])
def test_tool_numbers_for_a_token_count(size):
    numbers = {"size": "180K", "budget": 180_000, "selection": 144_000, "ceiling": 270_000}
    assert vc.tool_numbers(size) == numbers
    assert vc.tool_numbers(size, window=1_000_000) == {**numbers, "target": 0.42}


@pytest.mark.parametrize("size,label,budget", [
    ("30K", "30K", 30_000), ("30000", "30K", 30_000), ("300K", "300K", 300_000),
    (300_000, "300K", 300_000), ("123456", "123456", 123_456), ("250K", "250K", 250_000),
])
def test_tool_numbers_bounds_are_inclusive_and_a_count_keeps_its_own_label(size, label, budget):
    numbers = vc.tool_numbers(size)
    assert (numbers["size"], numbers["budget"]) == (label, budget) and "target" not in numbers
    assert vc.tool_numbers(size, window=1_000_000)["target"] == (numbers["ceiling"] + 150_000) / 1_000_000


@pytest.mark.parametrize("size", [
    "29999", "29K", "301K", "300001", "0", 29_999, 301_000, "huge", "", " ",
    "180M", "1.5K", "-180K", "+180K", "180 K", "180_000", "[ap:TZ75CF]", True, 180_000.0,
])
def test_tool_numbers_refuses_anything_else_naming_the_valid_forms(size):
    with pytest.raises(ValueError) as error:
        vc.tool_numbers(size)
    assert str(error.value) == (
        f"invalid size {size!r}: use small (60K), medium (150K), large (250K, the default), "
        "or a token count from 30K to 300K, written 180K, 180k or 180000"
    )


def test_ordinary_keys_stay_byte_identical_beside_tool_mode():
    words = "Tell me more about that."
    assert vc.account_key(PROGRAM, None) == "cd521bbc7d0ebc6bdf161ad0cbc5e3947e7ddc9b8ca6e61b78dcf60a26a99928"
    assert vc.account_key(PROGRAM, words) == "744fac59f889ef71656fd88fefbac780a7dd97baf801ef87014889b27af87359"
    assert vc.account_key(PROGRAM, "Où en est-on ? 雪") == "10d8bd0c13d8444d1419e2c3318bdda1ba16b58b98e85696c4604c565c199198"


@pytest.mark.parametrize("asker, marker, expected", [
    (None, False, {"kind": "not_recorded"}),
    ({"kind": "manager", "program": None, "own": False}, False, None),
    ({"kind": "fork", "program": None, "own": False}, False, None),
    ({"kind": "unknown", "program": None, "own": False}, False, {"kind": "unknown"}),
    ({"kind": "conductor", "program": "[ap:PROGRM]", "own": True}, False, {"kind": "conductor", "own": True}),
    ({"kind": "worker", "program": "[ap:OTHER1]", "own": False}, False, {"kind": "worker", "own": False}),
    ({"kind": "helper", "program": None, "own": False}, False, {"kind": "helper"}),
    ({"kind": "session", "program": None, "own": False}, False, {"kind": "session"}),
    ({"kind": "inbox", "program": None, "own": False}, False, {"kind": "inbox"}),
    (None, True, {"kind": "prompt_author"}),
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, True, {"kind": "prompt_author"}),
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, False, None),
])
def test_who_asked_an_entry_is_dan_or_an_agent_by_its_asker_and_its_marker(asker, marker, expected):
    assert vc.agent_asker(asker, prompt_author=marker) == expected
    if not asker:
        assert vc.agent_asker(asker) == {"kind": "not_recorded"}
    elif asker["kind"] == "prompt_author":
        assert vc.agent_asker(asker) == {"kind": "prompt_author", "own": True}
    else:
        assert vc.agent_asker(asker) == expected


def test_a_program_locks_through_two_cache_handles(cache):
    other = vc.Cache(PROGRAM, cache.root, cache.scratch)
    with cache.lock():
        with pytest.raises(BlockingIOError):
            with other.lock(blocking=False):
                pytest.fail("A second program flock was admitted.")
        with other.lock("run-one", blocking=False):
            pass
    with other.lock(blocking=False):
        pass


def test_body_blobs_are_atomic_verified_and_run_keyed(cache):
    body_path, body_sha = cache.write_body_blob("run-one", "THE ANSWER · café — ✅\n")
    assert Path(body_path).name == "run-one.md"
    assert hashlib.sha256(Path(body_path).read_bytes()).hexdigest() == body_sha
    assert cache.read_body_blob(body_path, body_sha) == "THE ANSWER · café — ✅\n"
    with pytest.raises(ValueError, match="body_sha256_mismatch"):
        cache.read_body_blob(body_path, "0" * 64)
    Path(body_path).write_text("Corrupted bytes.", encoding="utf-8")
    with pytest.raises(ValueError, match="body_sha256_mismatch"):
        cache.read_body_blob(body_path, body_sha)
    assert not list(cache.directory.glob("blobs/.*.tmp-*"))


def test_the_permanent_question_record_is_fsynced_and_never_swept(cache):
    record = vc.question_record(
        record="run-one", program=PROGRAM, key="key", question="Why?", answer="Because.",
        asked_at=NOW - 10, answered_at=NOW, asker={"kind": "manager"},
    )
    cache.save_question(record)
    stored = cache.load_question("run-one")
    assert stored["answer"] == "Because." and stored["program"] == PROGRAM
    assert stored["answerSha256"] == hashlib.sha256(b"Because.").hexdigest()
    assert json.loads(cache.question_path("run-one").read_text())["runId"] == "run-one"
    assert cache.questions() == [stored] and cache.questions(limit=0) == [stored]
