"""Offline cache/cadence tests with fake clocks and owned temporary roots only."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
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


def account(*, at=NOW - vc.HOUR, hint=None, mode="summary", configuration=None, **extra):
    config = deepcopy(CONFIG if configuration is None else configuration)
    return {"program": PROGRAM, "hint": hint, "mode": mode,
            "account": {"status": "ready", "text": "FOR\n\nThe story so far.\n\nSTATUS\nReady.",
                        "at": at, "model": config.get("model"), "effort": config.get("effort"),
                        "seconds": 3.5, "usage": {"input": 123}},
            "configuration": config, "cut": {"nodes": ["observed"]},
            "purposeFingerprint": "purpose-v1", "watermark": {"conductor": 3},
            "lastFullAt": at, "deltaCount": 0, "estimatedTokens": 100_000,
            "lastUseAt": at, **extra}


def save_account(cache, *, hint=None, mode="summary", **kwargs):
    key = vc.account_key(cache.program_uuid, hint)
    cache.save_entry(key, account(hint=hint, mode=mode, **kwargs))
    return key


def packet(*, text="A self-contained gathering.\n", last_use=OLD, **extra):
    return {"text": text, "at": OLD, "lastUseAt": last_use, "hint": None,
            "mode": "summary", "policy": vc.POLICY,
            "sources": [{"handle": "source", "full": True, "hash": "known"}], **extra}


def process_start():
    text = Path(f"/proc/{os.getpid()}/stat").read_text()
    return text[text.rindex(")") + 2:].split()[19]


def make_run(cache, run_id, *, state="ready", last_use=OLD, **extra):
    receipt = {"state": state, "lastUseAt": last_use, **extra}
    cache.save_run(run_id, receipt)
    path = cache.scratch / run_id
    path.mkdir(parents=True)
    (path / "run.json").write_text(json.dumps(cache.load_run(run_id)), encoding="utf-8")
    (path / "prepared.txt").write_text("Owned prepared evidence.", encoding="utf-8")
    return path


def idle_program(cache):
    cache.save_program({"lastUseAt": OLD, "fallback": "do not relabel"})
    cache.store_gathering(packet())
    key = save_account(cache, at=OLD, lastUseAt=OLD)
    return key


def test_exact_unicode_hint_identity_and_fixed_utf8_key():
    hint = '  Why\nNow: unchanged\u2028\u2029 café 雪 "quoted"  '
    assert vc.effective_hint(hint) == hint
    expected = hashlib.sha256(json.dumps([PROGRAM, hint], ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
    assert vc.account_key(PROGRAM, hint) == expected
    assert len(expected) == 64
    assert vc.account_key(PROGRAM, hint) != vc.account_key(PROGRAM, hint.strip())
    assert vc.account_key(PROGRAM, "Question") != vc.account_key(PROGRAM, "question")
    assert vc.account_key(PROGRAM, "a b") != vc.account_key(PROGRAM, "a  b")


def test_hint_forms_normalize_to_one_key():
    """--hint, --hint-file PATH and --hint-file - (a heredoc, possibly with Windows line endings) make one key."""
    inline = "What needs my decision?\nAnd why?"
    for variant in (inline + "\n", inline + "\r\n", inline + "\n\n", "What needs my decision?\r\nAnd why?\r\n"):
        assert vc.normalize_hint(variant) == inline
        assert vc.account_key(PROGRAM, variant) == vc.account_key(PROGRAM, inline)
    assert vc.normalize_hint("  spaced  ") == "  spaced  "


@pytest.mark.parametrize("hint", [None, "", " \t\n\r", "\u2028\u2029"])
def test_effectively_unhinted_keys_share_identity(hint):
    assert vc.effective_hint(hint) is None
    assert vc.account_key(PROGRAM, hint) == vc.account_key(PROGRAM, None)


def test_default_roots_and_account_path(monkeypatch, tmp_path):
    assert vc.ROOT == Path.home() / ".local/state/opencode-companion/view-summaries/v2"
    assert vc.SCRATCH == Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
    monkeypatch.setattr(vc, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(vc, "SCRATCH", tmp_path / "scratch")
    store = vc.Cache(PROGRAM)
    assert store.directory == tmp_path / "cache" / PROGRAM
    assert store.account_path("key") == store.directory / "accounts/key/entry.json"
    assert store.run_path("run") == store.directory / "runs/run"


def test_requested_account_beats_newer_fallback_and_keeps_writer_provenance(cache):
    requested = save_account(cache, hint="My question", mode="research", at=NOW - 600,
                             configuration={**CONFIG, "model": "earlier-model", "effort": "medium"})
    save_account(cache, at=NOW)
    key, entry = cache.display(requested)
    assert key == requested and entry["hint"] == "My question" and entry["mode"] == "research"
    assert entry["configuration"]["model"] == entry["account"]["model"] == "earlier-model"
    assert entry["account"]["at"] == NOW - 600
    assert vc.choose_action(entry, CONFIG, now=NOW)["kind"] == "focus"
    # Writer properties are compatibility/provenance, not logical key inputs.
    assert requested == vc.account_key(PROGRAM, "My question")


def test_unhinted_standing_fallback_beats_newer_question_and_cold_failed_entry(cache):
    ordinary = save_account(cache, at=NOW - 10_000)
    save_account(cache, hint="Another question", mode="research", at=NOW)
    requested = vc.account_key(PROGRAM, "New question")
    cache.save_entry(requested, {"hint": "New question", "mode": "research",
                                 "attempt": {"state": "failed", "at": NOW}})
    key, entry = cache.display(requested)
    assert key == ordinary and entry["hint"] is None and entry["mode"] == "summary"
    assert entry["account"]["at"] == NOW - 10_000
    assert cache.load_entry(requested)["attempt"]["state"] == "failed"


def test_newest_usable_other_fallback_keeps_actual_focus_label(cache):
    save_account(cache, hint="Old question", mode="research", at=NOW - 100)
    newest = save_account(cache, hint="Newer question", mode="research", at=NOW)
    empty = vc.account_key(PROGRAM, None)
    cache.save_entry(empty, {"hint": None, "mode": "summary", "account": {"status": "ready", "text": " \n"}})
    key, entry = cache.display("missing")
    assert key == newest and entry["hint"] == "Newer question" and entry["mode"] == "research"
    entry["account"]["text"] = "Mutating a read does not mutate storage."
    assert cache.load_entry(newest)["account"]["text"] != entry["account"]["text"]


def test_empty_cache_and_run_receipt_round_trip(cache, capsys):
    assert cache.display("missing") == (None, None)
    assert cache.load_program() == {} and cache.load_gathering() is None
    assert cache.load_entry("missing") is None and cache.load_run("missing") is None
    assert cache.runs() == []
    cache.save_run("one", {"state": "launching", "requestedKey": "key", "configuration": CONFIG,
                           "ownerPid": os.getpid(), "ownerStart": process_start()})
    receipt = cache.load_run("one")
    assert receipt["program"] == PROGRAM and receipt["runId"] == "one" and receipt["state"] == "launching"
    assert cache.runs() == [receipt]
    assert capsys.readouterr() == ("", "")


def test_program_and_run_locks_are_flock_and_compose_with_saves(cache):
    other = vc.Cache(PROGRAM, cache.root, cache.scratch)
    with cache.lock():
        cache.save_program({"lastUseAt": NOW})
        with pytest.raises(BlockingIOError):
            with other.lock(blocking=False):
                pytest.fail("A second program flock was admitted.")
        with other.lock("run-one", blocking=False):
            other.save_run("one", {"state": "gathering"})
    with other.lock(blocking=False):
        assert other.load_program()["lastUseAt"] == NOW


def test_atomic_publications_use_unique_temps_and_failure_preserves_old_entry(cache, monkeypatch):
    made = []
    original_temp = vc.mark_files.tempfile.mkstemp
    original_replace = vc.mark_files.os.replace

    def temp(*args, **kwargs):
        fd, path = original_temp(*args, **kwargs)
        made.append(path)
        return fd, path

    monkeypatch.setattr(vc.mark_files.tempfile, "mkstemp", temp)
    key = save_account(cache)
    old = cache.load_entry(key)
    cache.save_entry(key, {**old, "lastUseAt": NOW})
    current = cache.load_entry(key)
    assert len(made) == 2 and made[0] != made[1]

    def failed_replace(source, target):
        if Path(target) == cache.account_path(key):
            raise OSError("Injected atomic replacement failure.")
        return original_replace(source, target)

    monkeypatch.setattr(vc.mark_files.os, "replace", failed_replace)
    with pytest.raises(OSError, match="Injected atomic"):
        cache.save_entry(key, {**current, "account": {"text": "Never published."}})
    assert cache.load_entry(key) == current
    assert not any(Path(path).exists() for path in made)


@pytest.mark.parametrize("broken", [b"not json", b"\xff", b"[]", b'{"account": []}', b'{"configuration": []}', b'{"hint": 4}'])
def test_damaged_entries_are_misses_without_hiding_a_usable_fallback(cache, broken):
    ordinary = save_account(cache)
    bad = cache.account_path("damaged")
    bad.parent.mkdir(parents=True)
    bad.write_bytes(broken)
    assert cache.load_entry("damaged") is None
    assert cache.display("damaged")[0] == ordinary
    assert set(cache.entries()) == {ordinary}


def test_explicit_read_error_is_a_miss_but_write_error_propagates(cache, monkeypatch):
    key = save_account(cache)
    original = Path.read_text

    def denied(path, *args, **kwargs):
        if path == cache.account_path(key):
            raise PermissionError("Injected unreadable entry.")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)
    assert cache.load_entry(key) is None
    monkeypatch.setattr(vc.mark_files, "publish", lambda *_: (_ for _ in ()).throw(OSError("No cache space.")))
    with pytest.raises(OSError, match="No cache space"):
        cache.save_program({"lastUseAt": NOW})


def test_unreadable_storage_lock_is_a_read_miss_not_a_successful_save(cache, monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError("The cache directory is unreadable.")

    monkeypatch.setattr(cache, "_storage", denied)
    assert cache.load_entry("key") is cache.load_run("run") is cache.load_gathering() is None
    assert cache.display("key") == (None, None)
    assert cache.entries() == cache.load_program() == {} and cache.runs() == []
    with pytest.raises(PermissionError):
        cache.save_entry("key", account())


def test_shared_packet_replacement_survives_scratch_deletion(cache):
    source = cache.scratch / "old-run" / "evidence.txt"
    source.parent.mkdir(parents=True)
    source.write_text("Actual rendered text, including 雪.\n", encoding="utf-8")
    cache.store_gathering(packet(text=source.read_text(encoding="utf-8"), servedHint="Question A"))
    source.unlink()
    assert cache.load_gathering()["text"] == "Actual rendered text, including 雪.\n"
    cache.store_gathering(packet(text="Replacement full gathering.\n", hint="Question B", mode="research"))
    loaded = cache.load_gathering()
    assert loaded["text"] == "Replacement full gathering.\n" and loaded["hint"] == "Question B"
    assert (cache.directory / "gathering.md").read_text() == loaded["text"]
    assert "text" not in json.loads((cache.directory / "gathering.json").read_text())
    assert len(list(cache.directory.glob("gathering*"))) == 2


def test_partial_or_damaged_packet_cannot_be_presented_as_coherent(cache, monkeypatch):
    cache.store_gathering(packet())
    (cache.directory / "gathering.md").write_text("Different bytes.")
    assert cache.load_gathering() is None
    original = vc._publish_json

    def fail_metadata(path, value):
        if path.name == "gathering.json":
            raise OSError("Injected metadata write failure.")
        return original(path, value)

    monkeypatch.setattr(vc, "_publish_json", fail_metadata)
    with pytest.raises(OSError, match="metadata write"):
        cache.store_gathering(packet(text="New text with no acknowledged metadata."))
    assert cache.load_gathering() is None


def test_touch_updates_only_request_use_and_keeps_generation_provenance(cache):
    key = save_account(cache, at=OLD, lastUseAt=OLD)
    cache.store_gathering(packet())
    cache.save_program({"lastUseAt": OLD, "fallback": key, "source": "metadata"})
    original = cache.load_entry(key)
    cache.touch(key, now=NOW)
    assert cache.load_entry(key) == {**original, "lastUseAt": NOW}
    assert cache.load_program() == {"program": PROGRAM, "lastUseAt": NOW, "fallback": key, "source": "metadata"}
    assert cache.load_gathering()["lastUseAt"] == NOW
    assert cache.load_gathering()["at"] == OLD


@pytest.mark.parametrize("age", [0, 100, vc.HOUR - 0.001])
def test_reports_continuations_quick_legs_and_other_program_changes_wait_inside_hour(age):
    entry = account(at=NOW - age)
    result = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] is None and result["regather"] is False
    assert result["nextAutomaticAt"] == entry["account"]["at"] + vc.HOUR


@pytest.mark.parametrize("age", [vc.HOUR, 2 * vc.HOUR, vc.DAY * 10])
def test_no_changes_means_no_call_whatever_account_age(age):
    result = vc.choose_action(account(at=NOW - age, lastFullAt=OLD, deltaCount=3), CONFIG,
                              {"changed": False}, now=NOW)
    assert result["kind"] is None and result["nextAutomaticAt"] is None


def test_message_and_outside_dependency_changes_are_not_program_triggers():
    result = vc.choose_action(account(at=OLD), CONFIG,
                              {"changed": False, "messagesChanged": True, "externalChanged": True,
                               "savedQueryChanged": True}, now=NOW)
    assert result["kind"] is None


@pytest.mark.parametrize("probe", [None, {}, {"changed": None}])
def test_unknown_freshness_after_hour_requests_probe_not_a_model_full(probe):
    result = vc.choose_action(account(at=OLD, deltaCount=3, estimatedTokens=100), CONFIG, probe, now=NOW)
    assert result["kind"] == "probe" and not result["regather"]


def test_missing_or_incompatible_account_is_focus_not_forced_regather():
    for entry in (None, {}, {"attempt": {"state": "failed", "at": NOW - vc.HOUR}},
                  account(at=NOW, configuration={**CONFIG, "model": "another-model"}),
                  account(at=NOW, configuration={**CONFIG, "effort": "medium"})):
        result = vc.choose_action(entry, CONFIG, {"changed": False}, now=NOW)
        assert result["kind"] == "focus" and not result["regather"]


@pytest.mark.parametrize("state,quota", [("failed", False), ("refused", True), ("quota-refused", False)])
@pytest.mark.parametrize("cold", [False, True])
@pytest.mark.parametrize("exception", ["missing", "configuration", "purpose", "policy"])
def test_failed_attempt_hour_precedes_cold_config_and_purpose_exceptions(state, quota, cold, exception):
    entry = {} if cold else account(at=OLD, lastFullAt=OLD, deltaCount=3)
    entry["attempt"] = {"state": state, "at": NOW - 100, "nextAutomaticAt": NOW + 3500,
                        "error": "The last attempt failed.", "quotaRefused": quota}
    probe = {"changed": True}
    config = dict(CONFIG)
    if exception == "configuration":
        config["model"] = "new-model"
    elif exception == "purpose":
        probe["purposeChanged"] = True
    elif exception == "policy":
        probe["policyChanged"] = True
    before = deepcopy(entry)
    result = vc.choose_action(entry, config, probe, now=NOW)
    assert result["kind"] is None and result["nextAutomaticAt"] == NOW + 3500
    assert entry == before


@pytest.mark.parametrize("cold", [False, True])
def test_explicit_refresh_overrides_failed_hour_and_regathers(cold):
    entry = {} if cold else account(at=NOW)
    entry["attempt"] = {"state": "failed", "at": NOW, "quotaRefused": True}
    result = vc.choose_action(entry, CONFIG, {"changed": False}, refresh=True, now=NOW)
    assert result["kind"] == "full" and result["regather"] and result["nextAutomaticAt"] is None


def test_failed_hour_boundary_allows_retry_without_moving_successful_state():
    entry = account(at=NOW - 7200, deltaCount=2, lastFullAt=NOW - 8000)
    entry["attempt"] = {"state": "failed", "at": NOW - vc.HOUR}
    before = deepcopy(entry)
    assert vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)["kind"] == "delta"
    assert entry == before
    assert vc.choose_action({"attempt": entry["attempt"]}, CONFIG, now=NOW)["kind"] == "focus"


@pytest.mark.parametrize("probe", [{"purposeChanged": True}, {"policyChanged": True}])
def test_purpose_and_policy_regather_even_inside_successful_hour(probe):
    result = vc.choose_action(account(at=NOW), CONFIG, probe, now=NOW)
    assert result["kind"] == "full" and result["regather"]


def test_semantic_policy_change_regathers_but_unrelated_head_does_not():
    entry = account(at=NOW, configuration={**CONFIG, "policy": "older-collection-policy"})
    assert vc.choose_action(entry, CONFIG, {"changed": False}, now=NOW)["regather"]
    entry = account(at=NOW, configuration={**CONFIG, "head": "old-head"})
    assert vc.choose_action(entry, {**CONFIG, "head": "new-head"}, now=NOW)["kind"] is None


@pytest.mark.parametrize("count,kind,regather", [(0, "delta", False), (1, "delta", False),
                                                  (2, "delta", False), (3, "full", True)])
def test_three_successful_deltas_then_next_due_full(count, kind, regather):
    result = vc.choose_action(account(deltaCount=count), CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == kind and result["regather"] == regather


@pytest.mark.parametrize("last_full,kind", [(NOW - vc.DAY + 1, "delta"), (NOW - vc.DAY, "full")])
def test_full_age_only_selects_full_for_due_new_program_material(last_full, kind):
    result = vc.choose_action(account(lastFullAt=last_full), CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == kind and result["regather"] == (kind == "full")
    assert vc.choose_action(account(lastFullAt=last_full, at=NOW - 100), CONFIG,
                            {"changed": True}, now=NOW)["kind"] is None


def test_standing_fallback_takes_the_newest_unhinted_account_of_any_earlier_mode(cache):
    # Earlier boom versions keyed the mode; their entries stay readable as fallbacks.
    legacy = hashlib.sha256(json.dumps([PROGRAM, None, "research"], separators=(",", ":")).encode()).hexdigest()
    cache.save_entry(legacy, account(mode="research", at=NOW - 10))
    save_account(cache, at=NOW - 500)
    save_account(cache, hint="A question", at=NOW)
    key, entry = cache.display(vc.account_key(PROGRAM, "Another question"))
    assert key == legacy and entry["hint"] is None and entry["mode"] == "research"


def test_an_earlier_boom_s_question_delta_follows_the_ordinary_rules():
    # builtOnStanding no longer exempts a question: questions are never built on the standing account now.
    entry = account(hint="A question", deltaCount=5, lastFullAt=NOW - 3 * vc.DAY, builtOnStanding=True)
    result = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == "full" and result["regather"]


def test_a_question_with_no_base_over_budget_is_always_a_full_gathered_build():
    for kind in ("focus", "delta"):
        plan = vc.plan_build({"kind": kind}, estimated=vc.BUDGET_TOKENS * 5, base={}, configuration=CONFIG,
                             changes_estimated=None, now=NOW)
        assert (plan["route"], plan["kind"]) == ("gathered", "full") and "no base account" in plan["reason"]


def test_follow_up_key_adds_the_earlier_questions_in_order_and_zero_is_today_s_key():
    words = "Tell me more about that."
    today = hashlib.sha256(json.dumps([PROGRAM, words], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert vc.account_key(PROGRAM, words) == vc.account_key(PROGRAM, words, thread=[]) == today
    assert vc.account_key(PROGRAM, words, thread=None) == today
    one, two = vc.account_key(PROGRAM, words, thread=["k1"]), vc.account_key(PROGRAM, words, thread=["k2"])
    assert len({today, one, two}) == 3  # the same words in two threads never share an answer
    assert vc.account_key(PROGRAM, words, thread=["k1", "k2"]) != vc.account_key(PROGRAM, words, thread=["k2", "k1"])
    assert vc.account_key(PROGRAM, None) == vc.account_key(PROGRAM, None, thread=[])


def test_earlier_questions_are_the_newest_ten_answered_questions_oldest_first(cache):
    save_account(cache, at=NOW - 50)  # the standing account is never a candidate
    keys = [save_account(cache, hint=f"Question {n}", at=NOW - 1000 + n) for n in range(12)]
    save_account(cache, hint="Same words", at=NOW - 10)
    cache.save_entry(vc.account_key(PROGRAM, "Failed"), {"hint": "Failed", "attempt": {"state": "failed", "at": NOW}})
    rows = vc.earlier_questions(cache.entries(), "Same words")
    assert [row["key"] for row in rows] == keys[2:]
    assert [row["hint"] for row in rows][:2] == ["Question 2", "Question 3"] and rows[-1]["at"] == NOW - 1000 + 11
    assert len(vc.earlier_questions(cache.entries(), "Another")) == 10 and vc.earlier_questions({}, "Any") == []


def test_a_question_stored_standalone_joins_the_shared_history_like_any_other(cache):
    """B1 ([ap:NO3P6I] §1.1, Dan: "no standalone mode"): a stored `standalone` mark no longer keeps a question out of
    the earlier questions; it is offered like any other, before and after a claim."""
    dans = save_account(cache, hint="Dan's question", at=NOW - 20)
    agents = save_account(cache, hint="An agent's question", at=NOW - 10, standalone=True)
    assert [row["key"] for row in vc.earlier_questions(cache.entries(), "Next")] == [dans, agents]
    cache.touch(agents, now=NOW, claim=True)  # the same words asked again
    assert "standalone" not in cache.load_entry(agents)
    assert [row["key"] for row in vc.earlier_questions(cache.entries(), "Next")] == [dans, agents]


def test_dans_own_newest_questions_join_the_window_when_more_than_ten_author_questions_crowd_them_out(cache):
    """K2 ([ap:IFKFO0] §2): twelve recent prompt-author questions would fill the newest-ten window alone; Dan's own
    newest three stay offered beside it, oldest first, each row saying who asked."""
    save_account(cache, at=NOW - 3000)  # the standing account is never a candidate
    dans = [save_account(cache, hint=f"Dan's question {n}", at=NOW - 2000 + n) for n in range(5)]
    authors = [save_account(cache, hint=f"Author question {n}", at=NOW - 1000 + n, promptAuthor=True) for n in range(12)]
    rows = vc.earlier_questions(cache.entries(), "Following up on that: why?")
    assert [row["key"] for row in rows] == dans[2:] + authors[2:]
    assert [row["promptAuthor"] for row in rows] == [False] * 3 + [True] * 10
    assert len(rows) == vc.THREAD_WINDOW + vc.THREAD_HUMAN_RESERVE
    # Deterministic: the same entries, read in any order, give the same candidates in the same order.
    shuffled = dict(reversed(list(cache.entries().items())))
    assert [row["key"] for row in vc.earlier_questions(shuffled, "Following up on that: why?")] == dans[2:] + authors[2:]
    # One of Dan's in the window already: his newest three are the window's one and the two before it.
    late = save_account(cache, hint="Dan's late question", at=NOW - 500)
    rows = vc.earlier_questions(cache.entries(), "Next?")
    assert [row["key"] for row in rows] == dans[3:] + authors[3:] + [late]
    assert vc.earlier_questions(cache.entries(), "Next?", reserve=0) == rows[2:]  # the window alone, as before


def test_an_unmarked_history_is_dans_and_gives_exactly_the_newest_ten(cache):
    keys = [save_account(cache, hint=f"Question {n}", at=NOW - 1000 + n) for n in range(14)]
    rows = vc.earlier_questions(cache.entries(), "Another")
    assert [row["key"] for row in rows] == keys[4:] and not any(row["promptAuthor"] for row in rows)


def test_words_dan_asked_stay_his_when_a_prompt_author_asks_them_again(cache):
    dans = save_account(cache, hint="What changed?", at=NOW - 30)
    authors = save_tool_answer(cache, "What changed?", thread=["another-thread"], at=NOW - 10, promptAuthor=True)
    alone = save_account(cache, hint="Only the author asked this", at=NOW - 20, promptAuthor=True)
    rows = vc.earlier_questions(cache.entries(), "Next")
    # One row per words, the newest answer to them; the words are Dan's because he asked them too.
    assert [(row["key"], row["promptAuthor"]) for row in rows] == [(alone, True), (authors, False)]
    assert dans not in [row["key"] for row in rows]


@pytest.mark.parametrize("asker, marker, expected", [
    (None, False, None),  # legacy, unmarked: Dan's
    ({"kind": "manager", "program": None, "own": False}, False, None),
    ({"kind": "fork", "program": None, "own": False}, False, None),
    ({"kind": "unknown", "program": None, "own": False}, False, None),
    ({"kind": "conductor", "program": "[ap:PROGRM]", "own": True}, False, {"kind": "conductor", "own": True}),
    ({"kind": "worker", "program": "[ap:OTHER1]", "own": False}, False, {"kind": "worker", "own": False}),
    ({"kind": "helper", "program": None, "own": False}, False, {"kind": "helper"}),  # its program unknown
    ({"kind": "session", "program": None, "own": False}, False, {"kind": "session"}),
    ({"kind": "inbox", "program": None, "own": False}, False, {"kind": "inbox"}),
    (None, True, {"kind": "prompt_author"}),  # a legacy author's entry
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, True, {"kind": "prompt_author", "own": True}),
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, False, None),  # Dan claimed it (marker gone)
])
def test_who_asked_an_entry_is_dan_or_an_agent_by_its_asker_and_its_marker(asker, marker, expected):
    """[ap:NO3P6I] §1.5: Dan is his Manager, its forks and a caller with no session; legacy and unmarked is his; any
    other kind is an agent's, with "own" only when its program is known. An entry's promptAuthor marker decides a
    prompt author's question; a slim record (no marker) goes by its asker."""
    assert vc.agent_asker(asker, prompt_author=marker) == expected
    if not asker:
        assert vc.agent_asker(asker) is None
    elif asker["kind"] == "prompt_author":
        assert vc.agent_asker(asker) == {"kind": "prompt_author", "own": True}
    else:
        assert vc.agent_asker(asker) == expected


def test_agents_questions_are_marked_and_never_crowd_out_dans_own(cache):
    """Every agent kind, not only a prompt author, is marked on its row and kept out of Dan's reserve; his Manager's,
    a fork's and legacy questions are his."""
    save_account(cache, at=NOW - 3000)
    manager = {"kind": "manager", "session": "cc-m", "runtime": "claude", "program": None, "own": False}
    dans = [save_account(cache, hint=f"Dan's question {n}", at=NOW - 2000 + n, **({"asker": manager} if n % 2 else {}))
            for n in range(4)]
    conductor = {"kind": "conductor", "session": "cc-c", "runtime": "claude", "program": "[ap:PROGRM]", "own": True}
    worker = {"kind": "worker", "session": "ses_w", "runtime": "opencode", "program": "[ap:OTHER1]", "own": False}
    agents = [save_account(cache, hint=f"Agent question {n}", at=NOW - 1000 + n,
                           asker=conductor if n % 2 else worker) for n in range(11)]
    rows = vc.earlier_questions(cache.entries(), "Following up on that: why?")
    assert [row["key"] for row in rows] == dans[1:] + agents[1:]
    assert [row["asker"] for row in rows[:3]] == [None] * 3 and not any(row["promptAuthor"] for row in rows)
    assert rows[3]["asker"] == {"kind": "conductor", "own": True} and rows[4]["asker"] == {"kind": "worker", "own": False}
    # Words an agent and Dan both asked are Dan's.
    save_tool_answer(cache, "Agent question 10", at=NOW - 100, asker=manager)
    again = {row["hint"]: row for row in vc.earlier_questions(cache.entries(), "Next?")}
    assert again["Agent question 10"]["asker"] is None


def test_dans_look_claims_a_prompt_authors_answer_and_an_ordinary_use_keeps_it(cache):
    authors = save_account(cache, hint="An author's question", at=NOW - 10, promptAuthor=True)
    cache.touch(authors, now=NOW)  # an ordinary use (the author's own look, a --wait-on) keeps it the author's
    assert cache.load_entry(authors)["promptAuthor"] is True
    cache.touch(authors, now=NOW, claim=True)  # claim alone is about --standalone
    assert cache.load_entry(authors)["promptAuthor"] is True
    cache.touch(authors, now=NOW, human=True)  # the same words asked by Dan
    assert "promptAuthor" not in cache.load_entry(authors)
    assert [row["promptAuthor"] for row in vc.earlier_questions(cache.entries(), "Next")] == [False]


def test_follow_up_decisions_are_kept_per_words_and_pruned_after_a_week(cache):
    cache.save_thread("old", {"candidates": ["a"], "related": []}, now=NOW - vc.IDLE_SECONDS - 1)
    cache.save_thread("words", {"candidates": ["a", "b"], "related": ["b"]}, now=NOW)
    assert cache.load_thread("words") == {"candidates": ["a", "b"], "related": ["b"], "at": NOW}
    assert cache.load_thread("old") is None and cache.load_thread("missing") is None


def test_idle_program_sweep_also_removes_follow_up_decisions(cache):
    idle_program(cache)
    cache.save_thread("words", {"candidates": ["a"], "related": ["a"]}, now=OLD)
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["threads"] == 1 and cache.load_thread("words") is None and counts["errors"] == 0


def base(**extra):
    return account(**{"at": NOW - 600, "lastFullAt": NOW - 600, "deltaCount": 0, **extra})


@pytest.mark.parametrize("estimated", [1_000, 100_000, vc.BUDGET_TOKENS])
def test_under_budget_every_build_is_a_full_direct_rebuild(estimated):
    for kind in ("delta", "focus", "full"):
        plan = vc.plan_build({"kind": kind}, estimated=estimated, base=base(), configuration=CONFIG,
                             changes_estimated=10, now=NOW)
        assert (plan["route"], plan["kind"], plan["overBudget"]) == ("direct", "full", False)


def test_over_budget_due_update_is_a_gathered_delta_on_a_fresh_base():
    plan = vc.plan_build({"kind": "delta"}, estimated=vc.BUDGET_TOKENS + 1, base=base(), configuration=CONFIG,
                         changes_estimated=40_000, now=NOW)
    assert (plan["route"], plan["kind"]) == ("gathered", "delta")


@pytest.mark.parametrize("why,kwargs", [
    ("no base", {"base": {}}),
    ("three deltas", {"base": base(deltaCount=3)}),
    ("a day", {"base": account(at=NOW - 600, lastFullAt=NOW - vc.DAY, deltaCount=1)}),
    ("another writer", {"base": base(configuration={**CONFIG, "effort": "medium"})}),
    ("changes over budget", {"changes_estimated": vc.BUDGET_TOKENS + 1}),
    ("changes unmeasured", {"changes_estimated": None}),
    ("owed full", {"action": {"kind": "full", "regather": True, "reason": "Explicit refresh."}}),
])
def test_over_budget_full_rebuild_is_owed(why, kwargs):
    params = {"action": {"kind": "delta"}, "base": base(), "changes_estimated": 10_000, **kwargs}
    plan = vc.plan_build(params.pop("action"), estimated=900_000, configuration=CONFIG, now=NOW, **params)
    assert (plan["route"], plan["kind"]) == ("gathered", "full"), why


def test_opus_estimate_is_characters_over_two_point_two():
    assert vc.opus_tokens("x" * 2200) == 1000 and vc.opus_tokens(3_552_238) == 1_614_654


# Tool mode: the sizes, the keys, the candidates and the route plan.

SMALL = {"size": "small", "budget": 60_000, "selection": 48_000, "ceiling": 90_000, "target": 0.24}
MEDIUM = {"size": "medium", "budget": 150_000, "selection": 120_000, "ceiling": 225_000, "target": 0.375}
LARGE = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000, "target": 0.525}


def test_tool_mode_constants():
    assert vc.TOOL_SIZES == {"small": 60_000, "medium": 150_000, "large": 250_000}
    assert (vc.THREAD_GUARD_TOKENS, vc.ELIDE_CHARS, vc.ELIDE_HEAD, vc.ELIDE_TAIL) == (80_000, 4_000, 2_500, 1_000)


@pytest.mark.parametrize("size,numbers", [("small", SMALL), ("medium", MEDIUM), ("large", LARGE),
                                          (None, LARGE), (" Medium\n", MEDIUM), ("LARGE", LARGE)])
def test_tool_numbers_for_the_three_words_and_the_default(size, numbers):
    assert vc.tool_numbers(size) == numbers


@pytest.mark.parametrize("size", ["180K", "180k", "180000", 180_000, " 180K "])
def test_tool_numbers_for_a_token_count(size):
    assert vc.tool_numbers(size) == {"size": "180K", "budget": 180_000, "selection": 144_000,
                                     "ceiling": 270_000, "target": 0.42}


@pytest.mark.parametrize("size,label,budget", [("30K", "30K", 30_000), ("30000", "30K", 30_000),
                                               ("300K", "300K", 300_000), (300_000, "300K", 300_000),
                                               ("123456", "123456", 123_456), ("250K", "250K", 250_000)])
def test_tool_numbers_bounds_are_inclusive_and_a_count_keeps_its_own_label(size, label, budget):
    numbers = vc.tool_numbers(size)
    assert (numbers["size"], numbers["budget"]) == (label, budget)
    assert numbers["target"] == (numbers["ceiling"] + 150_000) / 1_000_000


@pytest.mark.parametrize("size", ["29999", "29K", "301K", "300001", "0", 29_999, 301_000, "huge", "", " ",
                                  "180M", "1.5K", "-180K", "+180K", "180 K", "180_000", "[ap:TZ75CF]",
                                  True, 180_000.0])
def test_tool_numbers_refuses_anything_else_naming_the_valid_forms(size):
    with pytest.raises(ValueError) as error:
        vc.tool_numbers(size)
    assert str(error.value) == (f"invalid size {size!r}: use small (60K), medium (150K), large (250K, the default), "
                                "or a token count from 30K to 300K, written 180K, 180k or 180000")


def _key(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def test_ordinary_keys_stay_byte_identical_beside_tool_mode():
    # Digests computed on main before tool mode: every stored account keeps its key, and POLICY stays.
    words = "Tell me more about that."
    assert vc.account_key(PROGRAM, None) == "cd521bbc7d0ebc6bdf161ad0cbc5e3947e7ddc9b8ca6e61b78dcf60a26a99928"
    assert vc.account_key(PROGRAM, words) == "744fac59f889ef71656fd88fefbac780a7dd97baf801ef87014889b27af87359"
    assert (vc.account_key(PROGRAM, words, thread=["k1", "k2"]) == vc.account_key(PROGRAM, words, ("k1", "k2"))
            == "892d37d9ce56cb27f2306d26451d41997b23f8d30e377ed276605cb7c3e68eef")
    assert vc.account_key(PROGRAM, "Où en est-on ? 雪") == "10d8bd0c13d8444d1419e2c3318bdda1ba16b58b98e85696c4604c565c199198"
    assert vc.account_key(PROGRAM, words, thread=["k1", "k2"], tools=False) == _key([PROGRAM, words, ["k1", "k2"]])
    assert vc.account_key(PROGRAM, words, tools=None) == vc.account_key(PROGRAM, words, thread=[], tools=False)


def test_tool_and_bypass_keys_are_distinct_from_ordinary_keys_and_from_each_other():
    words, offered = "Tell me more about that.", ["k1", "k2", "k3"]
    own = vc.account_key(PROGRAM, words, tools=True)
    selected = vc.account_key(PROGRAM, words, thread=["k2"], tools=True)
    bypass = vc.account_key(PROGRAM, words, thread={"all": offered}, tools=True)
    assert own == _key([PROGRAM, words, "tools"])
    assert selected == _key([PROGRAM, words, ["k2"], "tools"])
    assert bypass == _key([PROGRAM, words, {"all": offered}, "tools"])
    ordinary = {vc.account_key(PROGRAM, words), vc.account_key(PROGRAM, words, thread=["k2"]),
                vc.account_key(PROGRAM, words, thread=offered)}
    tool = {own, selected, bypass, vc.account_key(PROGRAM, words, thread=offered, tools=True)}
    assert len(ordinary) == 3 and len(tool) == 4 and not ordinary & tool
    # None attached, a combiner failure, an empty bypass: the question's own tool key.
    assert (vc.account_key(PROGRAM, words, thread=[], tools=True) == vc.account_key(PROGRAM, words, thread=None, tools=True)
            == vc.account_key(PROGRAM, words, thread={"all": []}, tools=True) == own)
    # The size is a cost knob, never identity: the run's numbers mark tool mode as True does.
    assert (vc.account_key(PROGRAM, words, tools=vc.tool_numbers("small"))
            == vc.account_key(PROGRAM, words, tools=vc.tool_numbers("300K")) == own)
    assert vc.account_key(PROGRAM, words, thread={"all": ("k1", "k2", "k3")}, tools=True) == bypass
    with pytest.raises(ValueError, match="bypass thread"):
        vc.account_key(PROGRAM, words, thread={"related": ["k2"]}, tools=True)


def save_tool_answer(cache, hint, *, thread=None, **kwargs):
    key = vc.account_key(cache.program_uuid, hint, thread=thread, tools=True)
    cache.save_entry(key, account(hint=hint, mode="tools", **kwargs))
    return key


def test_earlier_questions_offer_one_candidate_per_words_the_newest_answer_of_either_mode(cache):
    save_account(cache, hint="Why did unit 3 change its approach?", at=NOW - 900)
    tool = save_tool_answer(cache, "Why did unit 3 change its approach?", at=NOW - 100)
    save_tool_answer(cache, "What does the code do now?", at=NOW - 800)
    ordinary = save_account(cache, hint="What does the code do now?", at=NOW - 200)
    first = vc.account_key(PROGRAM, "Tell me more.", thread=["thread-a"])
    cache.save_entry(first, account(hint="Tell me more.", at=NOW - 700))
    second = vc.account_key(PROGRAM, "Tell me more.", thread=["thread-b"])
    cache.save_entry(second, account(hint="Tell me more.", at=NOW - 300))
    # A newer answer that is unusable leaves the older usable answer; one stored standalone (the retired
    # --standalone) is an ordinary newer answer now (B1: every question joins the shared history).
    tests = save_account(cache, hint="And the tests?", at=NOW - 600)
    cache.save_entry(vc.account_key(PROGRAM, "And the tests?", tools=True),
                     {"hint": "And the tests?", "mode": "tools", "attempt": {"state": "failed", "at": NOW - 50}})
    save_account(cache, hint="Who decided?", at=NOW - 650)
    decided = save_tool_answer(cache, "Who decided?", at=NOW - 40, standalone=True)
    # These same words are never offered, whichever mode answered them.
    save_tool_answer(cache, "Next question", at=NOW - 30)
    save_account(cache, hint="Next question", at=NOW - 20)
    rows = vc.earlier_questions(cache.entries(), "Next question")
    assert [row["key"] for row in rows] == [tests, second, ordinary, tool, decided]
    assert [row["hint"] for row in rows] == ["And the tests?", "Tell me more.", "What does the code do now?",
                                             "Why did unit 3 change its approach?", "Who decided?"]
    assert [row["at"] for row in rows] == [NOW - 600, NOW - 300, NOW - 200, NOW - 100, NOW - 40]
    assert rows[-2]["entry"]["mode"] == "tools" and rows[-3]["entry"]["mode"] == "summary"


def test_the_ten_earlier_questions_count_distinct_words(cache):
    # Each words' two answers sit side by side in time: counted per answer, the ten would be five words.
    newest = []
    for n in range(12):
        save_account(cache, hint=f"Question {n}", at=NOW - 1000 + 2 * n)
        newest.append(save_tool_answer(cache, f"Question {n}", at=NOW - 1000 + 2 * n + 1))
    rows = vc.earlier_questions(cache.entries(), "Another")
    assert [row["key"] for row in rows] == newest[2:]
    assert [row["hint"] for row in rows] == [f"Question {n}" for n in range(2, 12)]


@pytest.mark.parametrize("size", ["small", "medium", "large", "30K", "300K"])
def test_plan_build_with_a_tool_budget_always_gathers_and_names_its_job(size):
    budget = vc.tool_numbers(size)["budget"]
    for action in ({"kind": "focus"}, {"kind": "delta"}, {"kind": "full", "regather": True, "reason": "Explicit refresh."}):
        for estimated, route, job in ((1_000, "direct", "outside"), (budget, "direct", "outside"),
                                      (budget + 1, "gathered", "select"), (vc.CEILING_TOKENS * 2, "gathered", "select")):
            # A fresh base and small changes would make the sealed boom's due update a delta: never in tool mode.
            plan = vc.plan_build(action, estimated=estimated, base=base(), configuration=CONFIG,
                                 changes_estimated=10, now=NOW, budget=budget)
            assert (plan["kind"], plan["route"], plan["job"], plan["overBudget"]) == ("full", route, job, route == "gathered")
            assert (plan["estimatedTokens"], plan["budgetTokens"], plan["changesEstimatedTokens"]) == (estimated, budget, 10)
            assert plan["reason"].startswith("Tool mode: ") and ("over the budget" in plan["reason"]) == (route == "gathered")


def test_plan_build_without_a_budget_is_today_s_plan_byte_for_byte():
    # Pinned on main before tool mode: the sealed boom's plans gain no job and no budget.
    cases = [
        (dict(action={"kind": "focus"}, estimated=120_000, base={}, changes_estimated=None),
         '{"kind": "full", "route": "direct", "reason": "The whole packet fits the budget; the writer reads all of it '
         'with the question.", "overBudget": false, "estimatedTokens": 120000, "changesEstimatedTokens": null}'),
        (dict(action={"kind": "delta"}, estimated=vc.BUDGET_TOKENS + 1, base=base(), changes_estimated=40_000),
         '{"kind": "delta", "route": "gathered", "reason": "The packet is over the budget; the gatherer selects the '
         'evidence. A delta: the base account plus what the gatherer selects from the changes since it.", '
         '"overBudget": true, "estimatedTokens": 300001, "changesEstimatedTokens": 40000}'),
        (dict(action={"kind": "focus"}, estimated=900_000, base={}, changes_estimated=None),
         '{"kind": "full", "route": "gathered", "reason": "The packet is over the budget; the gatherer selects the '
         'evidence. There is no base account to build on; this is a full build.", "overBudget": true, '
         '"estimatedTokens": 900000, "changesEstimatedTokens": null}'),
    ]
    for params, expected in cases:
        action = params.pop("action")
        assert json.dumps(vc.plan_build(action, configuration=CONFIG, now=NOW, **params)) == expected
        assert json.dumps(vc.plan_build(action, configuration=CONFIG, now=NOW, budget=None, **params)) == expected
    with pytest.raises(TypeError):  # --research's forced gather is gone with it ([ap:GMOCN3] §12)
        vc.plan_build({"kind": "focus"}, estimated=5_000, base={}, configuration=CONFIG, now=NOW, forced=True)


def test_access_to_program_b_globally_cleans_abandoned_a_and_protects_fallback(cache):
    fallback = idle_program(cache)
    expired = save_account(cache, hint="Old question", mode="research", at=OLD + 20, lastUseAt=OLD)
    scratch = make_run(cache, "terminal-run", ownerPid=os.getpid(), ownerStart=process_start())
    other = vc.Cache("program-b", cache.root, cache.scratch)
    other.touch(now=NOW)
    assert cache.load_gathering() is None
    assert not cache.run_path("terminal-run").exists() and not scratch.exists()
    assert cache.load_entry(expired) is None
    assert cache.display("missing")[0] == fallback
    assert cache.load_entry(fallback)["mode"] == "summary"


def test_cleanup_protects_newest_other_when_no_unhinted_fallback_exists(cache):
    cache.save_program({"lastUseAt": OLD})
    older = save_account(cache, hint="Old", mode="research", at=OLD - 20, lastUseAt=OLD)
    newest = save_account(cache, hint="Actual research question", mode="research", at=OLD, lastUseAt=OLD)
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["accounts"] == 1 and counts["errors"] == 0
    assert cache.load_entry(older) is None
    key, displayed = cache.display("missing")
    assert key == newest and displayed["hint"] == "Actual research question" and displayed["mode"] == "research"


def test_cleanup_can_expire_a_damaged_entry_without_removing_fallback(cache):
    fallback = idle_program(cache)
    damaged = cache.account_path("damaged")
    damaged.parent.mkdir(parents=True)
    damaged.write_bytes(b"Not an account.")
    os.utime(damaged, (OLD, OLD))
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["accounts"] == 1 and not damaged.parent.exists()
    assert cache.display("missing")[0] == fallback


def test_last_cache_use_not_generation_or_source_age_controls_packet_expiry(cache):
    idle_program(cache)
    cache.touch(now=NOW)
    assert cache.load_gathering()["at"] == OLD
    assert vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)["gatherings"] == 0
    cache.save_program({"lastUseAt": OLD})
    cache.store_gathering(packet(at=NOW, last_use=OLD))
    # Generation is fresh, but the program/packet has not been requested.
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["gatherings"] == 1 and cache.load_gathering() is None


def test_account_expiry_uses_its_own_last_use_not_the_program_request(cache):
    fallback = idle_program(cache)
    old_focus = save_account(cache, hint="Unused focus", at=NOW, lastUseAt=OLD)
    used_focus = save_account(cache, hint="Recently used focus", at=OLD, lastUseAt=NOW)
    cache.save_program({"lastUseAt": NOW})
    vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert cache.load_entry(old_focus) is None
    assert cache.load_entry(used_focus) is not None and cache.load_entry(fallback) is not None
    assert cache.load_gathering() is not None


def test_global_sweep_is_throttled_and_another_sweeper_never_waits(cache):
    idle_program(cache)
    first = vc.cache_sweep(cache.root, cache.scratch, now=NOW)
    assert first["gatherings"] == 1
    cache.store_gathering(packet())
    assert vc.cache_sweep(cache.root, cache.scratch, now=NOW + 10)["gatherings"] == 0
    with vc._flock(cache.root / ".sweep.lock"):
        assert vc.cache_sweep(cache.root, cache.scratch, now=NOW + vc.SWEEP_SECONDS, force=True)["gatherings"] == 0
    assert vc.cache_sweep(cache.root, cache.scratch, now=NOW + vc.SWEEP_SECONDS)["gatherings"] == 1


def test_sweep_does_not_hold_one_descriptor_per_historical_run(cache, monkeypatch):
    idle_program(cache)
    for index in range(12):
        cache.save_run(f"run-{index}", {"state": "failed", "lastUseAt": OLD})
    original = vc._flock
    active = peak = 0

    @contextmanager
    def measured(path, blocking=True):
        nonlocal active, peak
        with original(path, blocking) as fd:
            run_lock = path.name.startswith("run-")
            active += int(run_lock)
            peak = max(peak, active)
            try:
                yield fd
            finally:
                active -= int(run_lock)

    monkeypatch.setattr(vc, "_flock", measured)
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["runs"] == 12 and counts["errors"] == 0
    assert peak == 1


def test_lifetime_run_lock_preserves_packet_accounts_and_scratch(cache):
    idle_program(cache)
    focus = save_account(cache, hint="Used by active update", at=OLD, lastUseAt=OLD)
    scratch = make_run(cache, "active-run", state="gathering")
    with cache.lock("run-active-run"):
        counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
        assert all(counts[kind] == 0 for kind in ("gatherings", "accounts", "runs", "scratch", "errors"))
        assert scratch.exists() and cache.load_gathering() is not None and cache.load_entry(focus) is not None
    # A stale active label without a surviving witness is abandoned work.
    vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert not scratch.exists() and cache.load_gathering() is None


@pytest.mark.parametrize("reader", ["owner", "waiter"])
def test_exact_positive_owner_or_waiter_preserves_active_files_and_packet(cache, reader):
    idle_program(cache)
    facts = ({"ownerPid": os.getpid(), "ownerStart": process_start()} if reader == "owner"
             else {"waiters": [{"pid": os.getpid(), "start": process_start()}]})
    state = "publishing" if reader == "owner" else "ready"
    scratch = make_run(cache, "witnessed-run", state=state, **facts)
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["runs"] == counts["scratch"] == counts["gatherings"] == 0
    assert scratch.exists() and cache.load_run("witnessed-run") is not None


@pytest.mark.parametrize("facts", [{"ownerPid": os.getpid()}, {"ownerPid": os.getpid(), "ownerStart": "wrong"}])
def test_pid_alone_or_recycled_process_is_not_active(cache, facts):
    idle_program(cache)
    scratch = make_run(cache, "lost-run", state="summarizing", **facts)
    vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert not scratch.exists() and cache.load_run("lost-run") is None


def test_busy_program_claim_preserves_its_run_and_scratch(cache):
    idle_program(cache)
    scratch = make_run(cache, "claimed-run", state="launching")
    with cache.lock():
        assert vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)["scratch"] == 0
        assert scratch.exists() and cache.load_gathering() is not None


def test_global_sweep_covers_orphan_scratch_and_keeps_active_or_recent_readers(cache):
    cache.scratch.mkdir(parents=True)
    for name in ("abandoned", "recent", "reader", "locked", "no-receipt"):
        path = cache.scratch / name
        path.mkdir()
        (path / "prepared.txt").write_text("Owned scratch.")
        if name != "no-receipt":
            receipt = {"runId": name, "state": "failed", "lastUseAt": NOW if name == "recent" else OLD}
            if name == "reader":
                receipt["waiters"] = [{"pid": os.getpid(), "start": process_start()}]
            (path / "run.json").write_text(json.dumps(receipt))
        os.utime(path, (OLD, OLD))
    durable = cache.root.parent / "durable-answer.md"
    durable.write_text("Not runtime garbage.")
    with vc._flock(cache.scratch / "locked" / "run.lock"):
        counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["scratch"] == 2
    assert not (cache.scratch / "abandoned").exists() and not (cache.scratch / "no-receipt").exists()
    assert all((cache.scratch / name).exists() for name in ("recent", "reader", "locked"))
    assert durable.read_text() == "Not runtime garbage."


def test_scratch_only_active_receipt_preserves_its_program_packet(cache):
    idle_program(cache)
    path = cache.scratch / "scratch-only"
    path.mkdir(parents=True)
    (path / "run.json").write_text(json.dumps({"program": PROGRAM, "state": "rendering", "lastUseAt": OLD,
                                               "ownerPid": os.getpid(), "ownerStart": process_start()}))
    vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert path.exists() and cache.load_gathering() is not None


def test_single_damaged_packet_component_is_counted_and_silent(cache, capsys):
    cache.save_program({"lastUseAt": OLD})
    (cache.directory / "gathering.md").write_text("Abandoned packet component.")
    counts = vc.cache_sweep(cache.root, cache.scratch, now=NOW, force=True)
    assert counts["gatherings"] == 1 and counts["errors"] == 0
    assert capsys.readouterr() == ("", "")
