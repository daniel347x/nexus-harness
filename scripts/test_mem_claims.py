"""Piece C: isolated index and Git tests, never History, a host or nexus-data."""
from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sys

import pytest
import seat_turn
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import claims, formats, seats, store
from memory.claims_store import ClaimsStore
from oc_export_git import Repo

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
WORDS = "The small sure fix should be made without asking me again."
REF = "h:claude:cc-fixture#d394e9cc-1111¶2"


def add_turn(db, key=REF.rsplit("¶", 1)[0], *, text=WORDS, cls="said", at=NOW, extra=()):
    db.upsert_doc({"key": key, "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": int(at.timestamp() * 1000)},
                  [{"class": "context", "text": "Dan's turn."},
                   {"class": "context", "text": "Manager context: " + "answering " * 100},
                   {"class": cls, "text": text}, *extra])
    db.commit()
    return key + "¶2"


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    db = store.open_index(tmp_path / "index.sqlite3")
    cfg = {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
           "claims_db_path": str(tmp_path / "state/claims.sqlite3"),
           "index_path": str(tmp_path / "index.sqlite3")}
    Path(cfg["state_dir"]).mkdir()
    monkeypatch.setattr(claims, "_now", lambda: NOW)
    monkeypatch.setattr(claims, "_ingest", lambda levels: None)
    identity = {"backend": None, "conversation": None}
    monkeypatch.setattr(seats, "caller_category", lambda: seats.caller_details(
        identity_reader=lambda: identity, record_reader=lambda *_: {
            "labels": {"kind": identity.get("category", "other")}})["category"])
    real_details = seats.caller_details
    monkeypatch.setattr(seats, "caller_details", lambda **kw: real_details(
        **(kw or {"identity_reader": lambda: identity, "record_reader": lambda *_: {
            "labels": {"kind": identity.get("category", "other")}}})))
    add_turn(db)
    yield Namespace(repo=repo, db=db, cfg=cfg, root=tmp_path, identity=identity)
    db.close()


def draft(**kwargs):
    return {"topic": "audits-and-findings", "topic_title": "Audits and findings",
            "topic_header": "The small sure changes Dan wants made.\nHis rules across programs.",
            "heading": "Make the small sure fix without asking",
            "kind": "rule", "scope": "standing", "holds_until": None,
            "programs": ["[ap:31RYU5]"], "quotes": [{"ref": REF, "text": WORDS}],
            "supersedes": [], **kwargs}


def add(env, *items, dry=False, run=None):
    path = env.root / "draft.yaml"
    path.write_text(yaml.safe_dump({"claims": list(items)}), encoding="utf-8")
    return claims.cmd_claim_add(Namespace(store=env.db, file=str(path), run=run,
                                         dry_run=dry, json=True), env.cfg)


def contents(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        return claims_store.list_claims()


def test_exact_quotation_and_topic_round_trip(env, capsys):
    assert add(env, draft()) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["commit"] == env.repo.head()
    value = contents(env)[0]
    assert value["id"] == "CLM-20261202-001"
    assert value["quotes"] == [{"ref": REF, "text": WORDS}]
    assert value["said_at"] == "2026-12-02T12:00:00Z"
    assert value["programs"] == ["[ap:31RYU5]"]
    assert value["body"] == WORDS
    text = env.repo.show("memory/claims/audits-and-findings.md")
    topic = formats.parse_topic_file(text)
    assert formats.parse_topic_file(formats.render_topic_file(topic)) == topic
    assert topic["header"].startswith("> The small sure changes")
    assert topic["claims"][0]["id"] == value["id"]
    assert topic["claims"][0]["quotes"] == [{"ref": REF, "text": WORDS}]
    assert "Reason: oc.sh mem claim add" in env.repo.head_message()
    assert "Level: 4\nWritten-By: terminal" in env.repo.head_message()


def test_changed_quotation_refused_and_other_claim_written(env, capsys):
    assert add(env, draft(quotes=[{"ref": REF, "text": WORDS.replace("small", "large")}]), draft()) == 1
    data = json.loads(capsys.readouterr().out)
    assert len(data["written"]) == 1
    assert "quotation" in data["refused"][0]["reason"]
    assert len(contents(env)) == 1


@pytest.mark.parametrize("cls", ["pasted", "unsure", "context"])
def test_class_rule_refuses_non_said(env, cls, capsys):
    ref = add_turn(env.db, "h:claude:cc-fixture#bad-class", cls=cls)
    before = env.repo.head()
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 1
    assert "quotation" in capsys.readouterr().out
    assert env.repo.head() == before


def test_said_ref_cannot_launder_pasted_words_in_same_turn(env, capsys):
    key = "h:claude:cc-fixture#mixed"
    ref = add_turn(env.db, key, text="An ordinary statement that is not the quotation.",
                   extra=[{"class": "pasted", "text": WORDS}])
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 1
    assert "quotation" in capsys.readouterr().out


@pytest.mark.parametrize("relayed", [False, True])
def test_said_to_pasted_ellipsis_is_refused_even_with_legacy_first_piece_reader(env, monkeypatch, capsys, relayed):
    from memory.quote import QuoteResult

    pasted = "These are an agent's pasted instructions and never Dan's words."
    original = add_turn(env.db, "h:claude:cc-fixture#mixed-pieces", extra=[
        {"class": "pasted", "text": pasted}])
    text = WORDS + " ... " + pasted
    ref = (add_turn(env.db, "h:claude:cc-fixture#relay-of-mixed", cls="relayed",
                    text="Dan rules: " + WORDS + "\n\n" + pasted)
           if relayed else original)
    # C's said-only check must remain independently effective even if the
    # shared reader merely validates the class of the first quotation piece.
    def first_piece_reader(db, text, *, source_ref=None, **kwargs):
        selected = source_ref or original
        source = db.chunk_by_ref(selected)
        return QuoteResult(True, ref=selected, doc=source["doc_key"], turn_ts=source["event_ts"],
                           session=source["session"], class_=source["class"])

    monkeypatch.setattr(claims.quote, "find", first_piece_reader)
    before = env.repo.head()
    assert add(env, draft(quotes=[{"ref": ref, "text": text}])) == 1
    data = json.loads(capsys.readouterr().out)
    assert "quotation" in data["refused"][0]["reason"]
    assert "said paragraphs" in data["refused"][0]["reason"]
    assert env.repo.head() == before


def test_ellipsis_across_two_said_paragraphs_still_passes(env):
    second = "This second paragraph is also Dan's own exact statement."
    ref = add_turn(env.db, "h:claude:cc-fixture#two-said-pieces",
                   extra=[{"class": "said", "text": second}])
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS + " ... " + second}])) == 0


def test_relay_replaced_with_said_original(env):
    ref = add_turn(env.db, "h:claude:cc-fixture#relayed", cls="relayed",
                   text="Dan rules: " + WORDS, at=NOW + timedelta(hours=1))
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 0
    assert contents(env)[0]["quotes"][0]["ref"] == REF
    assert contents(env)[0]["said_at"] == "2026-12-02T12:00:00Z"


def test_relay_without_original_is_refused(env, capsys):
    words = "Use a different exact statement with no original."
    ref = add_turn(env.db, "h:claude:cc-fixture#relayed-only", cls="relayed", text=words)
    assert add(env, draft(quotes=[{"ref": ref, "text": words}])) == 1
    assert "quotation" in capsys.readouterr().out
    assert not contents(env)


def test_superseding_and_id_allocation_share_one_commit(env):
    assert add(env, draft()) == 0
    old = contents(env)[0]
    before = env.repo.head()
    assert add(env, draft(topic="fixing", topic_title="Fixing", supersedes=[old["id"]])) == 0
    values = {item["id"]: item for item in contents(env)}
    assert sorted(values) == ["CLM-20261202-001", "CLM-20261202-002"]
    assert values[old["id"]]["state"] == "superseded"
    assert values[old["id"]]["superseded_by"] == "CLM-20261202-002"
    assert values["CLM-20261202-002"]["supersedes"] == [old["id"]]
    assert env.repo.git("rev-parse", "HEAD^").strip() == before
    assert sorted(env.repo.git(
        "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()) == [
        "memory/claims/audits-and-findings.md", "memory/claims/fixing.md"]


def test_claim_ids_follow_recovered_request_without_reusing_or_losing_claims(env, monkeypatch, capsys):
    from memory import gitwriter

    assert add(env, draft()) == 0
    before = env.repo.head()
    original_add = Repo.add

    def crash(repo, paths):
        original_add(repo, paths)
        raise RuntimeError("simulated crash after staging claims")

    with monkeypatch.context() as patch:
        patch.setattr(Repo, "add", crash)
        with pytest.raises(RuntimeError, match="simulated crash"):
            add(env, draft(heading="Interrupted claim in the existing topic"),
                draft(topic="recovered-topic", heading="Interrupted claim in a new topic"))
    active = gitwriter.list_requests(Path(env.cfg["state_dir"]))["active"]
    assert len(active) == 1 and active[0]["state"] == "pending" and active[0]["kind"] == "claim"
    # SQLite-first: the claims committed durably before their render request, so
    # the crash cost only the Markdown. Git still shows the first claim alone.
    assert env.repo.head() == before
    assert [item["id"] for item in formats.parse_topic_file(
        env.repo.show("memory/claims/audits-and-findings.md"))["claims"]] == ["CLM-20261202-001"]
    assert [item["id"] for item in contents(env)] == [
        f"CLM-20261202-{n:03d}" for n in range(1, 4)]
    capsys.readouterr()

    assert add(env, draft(heading="Next claim in the existing topic"),
               draft(topic="next-topic", heading="Next claim in a new topic")) == 0
    data = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in data["written"]] == ["CLM-20261202-004", "CLM-20261202-005"]
    final = contents(env)
    assert sorted(item["id"] for item in final) == [
        f"CLM-20261202-{n:03d}" for n in range(1, 6)]
    # The recovered request drained first, rendering the same durable store; the
    # second request follows it. No id was reused and the queue is empty.
    recovered = env.repo.git("rev-parse", "HEAD^").strip()
    assert env.repo.git("rev-parse", f"{recovered}^").strip() == before
    recovered_claims = [
        item
        for rel in ("memory/claims/audits-and-findings.md", "memory/claims/recovered-topic.md")
        for item in formats.parse_topic_file(env.repo.git("show", f"{recovered}:{rel}"))["claims"]]
    recovered_ids = {item["id"] for item in recovered_claims}
    assert {"CLM-20261202-002", "CLM-20261202-003"} <= recovered_ids
    assert recovered_ids <= {item["id"] for item in final}
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        head_claims = [
            item
            for topic in claims_store.list_topics()
            for item in formats.parse_topic_file(
                env.repo.show(f"memory/claims/{topic['slug']}.md"))["claims"]]
    assert sorted(item["id"] for item in head_claims) == [
        f"CLM-20261202-{n:03d}" for n in range(1, 6)]
    assert gitwriter.list_requests(Path(env.cfg["state_dir"]))["active"] == []


def test_inventory_and_ids_ignore_uncommitted_files(env):
    env.repo.write("memory/claims/fake.md", "# Fake\n\n## CLM-20261202-999 · Not committed\n".encode())
    assert add(env, draft()) == 0
    assert contents(env)[0]["id"] == "CLM-20261202-001"
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        assert "fake" not in {topic["slug"] for topic in claims_store.list_topics()}


def test_new_topic_requires_title_and_header(env, capsys):
    assert add(env, draft(topic_title=""), draft(topic_header="")) == 1
    assert capsys.readouterr().out.count("topic_title and topic_header") == 2
    assert not contents(env)
    assert add(env, draft()) == 0
    assert add(env, draft(topic_title="", topic_header="")) == 0


def test_default_holds_until_runs_from_said_at_not_written_at(env):
    old = NOW - timedelta(days=10)
    ref = add_turn(env.db, "h:claude:cc-fixture#old", at=old)
    assert add(env, draft(kind="priority", scope="time-bounded",
                          quotes=[{"ref": ref, "text": WORDS}])) == 0
    assert contents(env)[0]["holds_until"] == "2026-11-29T12:00:00Z"
    assert contents(env)[0]["said_at"] == "2026-11-22T12:00:00Z"
    assert "stale" not in contents(env)[0]


def test_quote_dates_preserve_level_one_milliseconds(env):
    stamp = NOW.replace(microsecond=123000)
    ref = add_turn(env.db, "h:claude:cc-fixture#millisecond-time", at=stamp)
    assert add(env, draft(kind="priority", quotes=[{"ref": ref, "text": WORDS},
                                                 {"ref": REF, "text": WORDS}])) == 0
    claim = contents(env)[0]
    assert claim["said_at"] == "2026-12-02T12:00:00.123Z"
    assert claim["quotes"][0]["ref"] == ref
    assert claim["holds_until"] == "2026-12-09T12:00:00.123Z"


@pytest.mark.parametrize("category", ["proxy", "desk", "manager", "other", "terminal", "claim-writer"])
def test_caller_categories_and_dry_run(env, category, capsys):
    if category != "terminal":
        env.identity.update(backend="claude", conversation="cc-writer", category=category,
                            kind="manager" if category == "manager" else "worker")
    before = env.repo.head()
    assert add(env, draft(), dry=True) == 0
    assert env.repo.head() == before
    assert not (env.repo.path / "memory/claims/audits-and-findings.md").exists()
    assert not contents(env)
    code = add(env, draft())
    allowed = category in {"terminal", "claim-writer"}
    assert code == (0 if allowed else 1)
    if allowed:
        assert contents(env)[0]["id"] == "CLM-20261202-001"
        assert ("Written-By: terminal" if category == "terminal"
                else "Written-By: claim-writer cc-writer") in env.repo.head_message()
    else:
        assert "caller is " + category in capsys.readouterr().out
        assert env.repo.head() == before
    # Listing never refuses a caller.
    assert claims.cmd_claims_list(Namespace(state="all", topic=None, json=True), env.cfg) == 0


def test_a1_selftest_json_draft_from_any_caller(env, capsys):
    env.identity.update(backend="opencode", conversation="ses-worker", kind="worker")
    path = env.root / "bad-quote.yaml"
    path.write_text(json.dumps({"claims": [draft(quotes=[{
        "ref": REF, "text": "A deliberately changed quotation: " + WORDS}])]}))
    before = env.repo.head()
    assert claims.cmd_claim_add(Namespace(store=env.db, file=str(path), run=None,
                                         dry_run=True, json=True), env.cfg) == 1
    assert "quotation" in capsys.readouterr().out
    assert env.repo.head() == before


def test_revoke_confirm_and_read_filters(env, capsys):
    assert add(env, draft(), draft(kind="priority", holds_until=NOW - timedelta(days=1))) == 0
    ident = contents(env)[0]["id"]
    args = Namespace(store=env.db, claim_id=ident, by_turn=REF, json=True)
    assert claims.cmd_claim_confirm(args, env.cfg) == 0
    assert contents(env)[0]["confirmed_at"] == "2026-12-02T12:00:00Z"
    assert claims.cmd_claims_list(Namespace(state="stale", topic=None, json=True), env.cfg) == 0
    rows = json.loads(capsys.readouterr().out.splitlines()[-1])["claims"]
    assert len(rows) == 1 and rows[0]["stale"]
    args.reason = "Dan replaced the rule."
    assert claims.cmd_claim_revoke(args, env.cfg) == 0
    assert contents(env)[0]["state"] == "revoked"
    assert contents(env)[0]["revoked"] == {"at": "2026-12-02T12:00:00Z",
                                          "reason": "Dan replaced the rule."}
    assert contents(env)[0]["heading"] == draft()["heading"]


@pytest.mark.parametrize("category", ["desk", "proxy"])
def test_all_write_commands_refuse_desk_and_proxy(env, category):
    assert add(env, draft()) == 0
    env.identity.update(backend="claude", conversation="cc-other", category=category, kind="worker")
    args = Namespace(store=env.db, claim_id=contents(env)[0]["id"], by_turn=REF,
                     reason="No permission.", run="CW-20261202-120000", json=True)
    before = env.repo.head()
    for fn in (claims.cmd_claim_revoke, claims.cmd_claim_confirm,
               claims.cmd_claims_horizon, claims.cmd_claims_finish):
        assert fn(args, env.cfg) == 1
        assert env.repo.head() == before


def test_horizon_sections_cap_and_unchanged_commit(env):
    items = [
        draft(kind="circumstance"), draft(kind="decision"), draft(kind="rule"),
        draft(kind="idea", scope="time-bounded", holds_until=NOW + timedelta(days=1)),
        draft(kind="plan", holds_until="2026-12-03T12:00:00Z"),
    ]
    assert add(env, *items) == 0
    args = Namespace(run=None, json=True)
    assert claims.cmd_claims_horizon(args, env.cfg) == 0
    sha = env.repo.head()
    text = env.repo.show("memory/horizon.md")
    for title in formats.HORIZON_SECTIONS:
        assert "## " + title in text
    assert "CLM-20261202-001" in text
    assert len(text.encode()) <= 15_360
    assert claims.cmd_claims_horizon(args, env.cfg) == 0
    assert env.repo.head() == sha
    # The cap applies in bytes even with non-ASCII headings.
    many = [{**contents(env)[0], "id": f"CLM-20261202-{n:03d}",
             "heading": "A dated rule about café choices " * 20} for n in range(300)]
    compiled = formats.render_horizon(many, NOW)
    assert len(compiled.encode()) <= 15_360
    assert "left out by cap" in compiled


def run_config(env, **settings):
    env.cfg.update({
        "seats": {
            "claim_writer": {"model": "anthropic/claude-opus-5-5", "effort": "xhigh", "context_target": 0.6},
            "helper_agent": "quick-ds41ollama-flash", "company_helper_agent": "quick-haiku55-high",
            **settings,
        },
        "workflowy": {"working_parent": "[ap:U3KYEY]"},
        "company_pattern": "Acme Project|AcmeCorp",
    })


def fake_launcher(monkeypatch, calls, *, error=None):
    real = seats.start_seat

    def start(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return {"execution_id": kwargs["execution_id"], "acknowledged": True}

    def launch(kind, folder, first_message, **kwargs):
        return real(kind, folder, first_message, **kwargs, start=start,
                    new_execution_id=lambda: "cc-12345678-1234-1234-1234-123456789abc",
                    launch_choice=lambda **kw: {"model": kw["model"], "effort": kw["variant"]})

    monkeypatch.setattr(seats, "start_seat", launch)


def fake_close_and_notice(monkeypatch, *, refused=False):
    """The host's close and the engine check's role:primary sender, recorded instead of called."""
    import oc_engine
    import seat_turn

    closes, notices = [], []

    def close(sid, decider, **kwargs):
        closes.append({"sid": sid, "decider": decider, **kwargs})
        return {"ok": False, "code": "refused", "why": "the host said no"} if refused else {"ok": True}

    monkeypatch.setattr(seat_turn, "close", close)
    monkeypatch.setattr(oc_engine, "send", lambda text, **kwargs: notices.append({"text": text, **kwargs})
                        or {"outcome": "pending", "message_id": "M-1"})
    return closes, notices


def running_run(env, *, started, session="cc-live-run", run="CW-20261202-110000"):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run(run, state="running", started_at_ms=int(started.timestamp() * 1000),
                                session_id=session, summary={"until": int(started.timestamp() * 1000)})


def test_digest_eastern_day_classes_context_abbreviation_and_fate(env):
    key = "h:claude:cc-fixture#11223344-abcd"
    said = "I confirm DR-20261202-001 and want the small fix made."
    pasted = "a pasted block " * 200 + "AcmeCorp"
    add_turn(env.db, key, text=said, at=NOW - timedelta(hours=2), extra=[
        {"class": "pasted", "text": pasted}, {"class": "relayed", "text": "Dan rules: " + WORDS},
        {"class": "unsure", "text": "| A table | not his own words |"}])
    env.db.add_edges([{"src": key + "¶2", "rel": "confirms", "dst": "ruling:DR-20261202-001"}])
    env.db.commit()
    bundle = claims.build_digest(env.db, "2026-12-02", company_pattern="AcmeCorp")
    assert bundle.day == "2026-12-02"
    assert bundle.turns == 2 and bundle.characters > len(pasted)
    assert bundle.company is True
    text = bundle.markdown
    assert "### 05:00 EST · Manager-Session-351 · turn 11223344 · " + key in text
    assert "> answering the Manager: " in text
    assert "Manager context:" not in text  # Only its last 600 characters.
    assert "[said ¶2] [answers DR-20261202-001] " + said in text
    assert f"[pasted ¶3 · {len(pasted):,} characters: {pasted[:200]}…]" in text
    assert pasted not in text
    assert "[relayed ¶4]" in text and "[unsure ¶5]" in text
    assert text.index("turn 11223344") < text.index("turn d394e9cc")
    # Before 05:00 UTC is still the prior Eastern day.
    add_turn(env.db, "h:claude:cc-fixture#previous-day", at=NOW.replace(hour=4))
    assert "previous" not in claims.build_digest(env.db, "2026-12-02").markdown
    # The printed zone follows daylight saving time, not a hard-coded EST.
    add_turn(env.db, "h:claude:cc-fixture#summer", at=NOW.replace(month=7))
    assert "08:00 EDT" in claims.build_digest(env.db, "2026-07-02").markdown


def test_run_files_first_message_agents_and_own_id(env, monkeypatch, capsys):
    run_config(env)
    assert claims.cmd_claims_horizon(Namespace(run=None, json=True), env.cfg) == 0
    lead = 'Dan said "' + WORDS + '" and "A quotation with no exact original here."'
    env.db.upsert_doc({"key": "wf:lead", "level": 2, "author": "manager", "kind": "anchor-point",
                       "event_ts": int(NOW.timestamp() * 1000) - 1000,
                       "session": "Manager-Session-351", "title": "Manager lead", "ap": "[ap:LEAD]"},
                      [{"class": "manager", "text": lead}])
    env.db.commit()
    add_turn(env.db, "h:claude:cc-fixture#company", text="Acme Project has a restricted-policy requirement.",
             at=NOW - timedelta(minutes=1))
    calls = []
    fake_launcher(monkeypatch, calls)
    # run is permitted even from a proxy caller.
    env.identity.update(backend="claude", conversation="cc-proxy", category="proxy", kind="worker")
    args = Namespace(store=env.db, since="1d", no_wait=True, json=True)
    assert claims.cmd_claims_run(args, env.cfg) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    folder = Path(env.cfg["state_dir"]) / "claims/runs" / data["run"]
    record = claims._previous_runs(env.cfg)[0]
    assert record["state"] == "running"
    assert record["session"] in data["wait_command"]
    assert record["since"] == int((NOW - timedelta(days=1)).timestamp() * 1000)
    assert record["until"] == int(NOW.timestamp() * 1000)
    assert sorted(p.name for p in folder.iterdir()) == [
        "candidates", "digest-2026-12-01.md", "digest-2026-12-02.md", "drafts", "helpers",
        "horizon.md", "inventory.md", "l2-leads.md"]
    leads = (folder / "l2-leads.md").read_text()
    assert "Manager lead · [ap:LEAD] · Manager-Session-351 · ref wf:lead" in leads
    assert "✓ " + REF in leads and "✗ not found" in leads
    labels = calls[0]["labels"]
    # The H05+H16 launch stamp adds accounting labels to every seat; the run
    # attribution this test owns is the exact kind, memory role and run label.
    assert (labels["kind"], labels["memory_role"], labels["run"]) == (
        "claim-writer", "claim-writer", data["run"])
    assert calls[0]["model"] == "anthropic/claude-opus-5-5"
    assert calls[0]["effort"] == "xhigh" and calls[0]["context_target"] == 0.6
    prompt = calls[0]["prompt"]
    assert "--parent-seat " + record["session"] in prompt
    assert "quick-ds41ollama-flash" in prompt and "quick-haiku55-high" in prompt
    assert "[ap:U3KYEY]" in prompt
    assert str(claims.stable_entry("scripts/oc.sh", origin=claims.__file__)) in prompt
    assert "mem claim add --run " + data["run"] in prompt
    assert "mem claims horizon --run " + data["run"] in prompt
    assert "mem claims finish --run " + data["run"] in prompt
    assert "a cut-off earlier run's included: never write one again" in prompt
    assert "mem search" in prompt and "mem show" in prompt and "mem verify" in prompt
    company = next(d for d in record["digests"] if d["company"])
    assert company["agent"] == "quick-haiku55-high"
    filled = Path(company["helper_prompt"]).read_text()
    assert company["path"] in filled and company["output"] in filled
    assert "‹digest path›" not in filled and "‹output path›" not in filled


def test_no_l2_leads_is_one_line_and_missing_horizon_is_not_copied(env, monkeypatch):
    run_config(env)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=True, json=True), env.cfg) == 0
    record = claims._previous_runs(env.cfg)[0]
    folder = Path(env.cfg["state_dir"]) / "claims/runs" / record["run"]
    assert not (folder / "horizon.md").exists()
    assert (folder / "l2-leads.md").read_text() == "No level-2 leads are indexed in this window.\n"


def test_l2_leads_reuse_verified_quote_and_relay_edges(env):
    key = "wf:edge-lead"
    env.db.upsert_doc({"key": key, "level": 2, "author": "manager", "kind": "anchor-point",
                       "event_ts": int(NOW.timestamp() * 1000) - 1000,
                       "session": "Manager-Session-351", "title": "A relayed lead"},
                      [{"class": "manager", "text": "The original span was cut across source chunks."}],
                      [{"src": key + "¶0", "rel": "relays", "dst": REF, "how": "verified",
                        "meta_json": {"quote": WORDS}}])
    env.db.commit()
    text = claims._l2_leads(env.db, int((NOW - timedelta(days=1)).timestamp() * 1000),
                            int(NOW.timestamp() * 1000))
    assert WORDS in text and "✓ " + REF in text


def test_run_seat_error_is_exit_three_and_failed_without_retry(env, monkeypatch):
    from oc_backend import SeatError

    run_config(env)
    calls = []
    fake_launcher(monkeypatch, calls, error=SeatError("Quota will not admit this seat."))
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=True, json=True), env.cfg) == 3
    record = claims._previous_runs(env.cfg)[0]
    assert record["state"] == "failed"
    assert record["session"] is None
    assert record["session_id"] is None
    assert record["finished_at"] == int(NOW.timestamp() * 1000)
    assert "Quota" in record["error"]
    assert len(calls) == 1


def test_refused_run_never_writes_prelaunch_session_and_next_run_recovers(env, monkeypatch):
    import oc_claude
    from oc_backend import SeatError

    run_config(env)
    real_start_seat = seats.start_seat
    observed_before_launch = []

    def refused_start(**kwargs):
        # message(eid) has already run inside seats.start_seat before start() is called;
        # the run row must still carry no session_id before the seat actually starts.
        observed_before_launch.append(claims._previous_runs(env.cfg)[0]["session"])
        raise SeatError("Max quota guard refused launch.\n   (nothing started)")

    monkeypatch.setattr(
        seats, "start_seat",
        lambda kind, folder, first_message, **kwargs: real_start_seat(
            kind, folder, first_message, **kwargs, start=refused_start,
            new_execution_id=lambda: "cc-11111111-1111-1111-1111-111111111111",
            launch_choice=lambda **kw: {"model": kw["model"], "effort": kw["variant"]}),
    )
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=True, json=True), env.cfg) == 3
    assert observed_before_launch == [None]
    failed = claims._previous_runs(env.cfg)[0]
    assert failed["state"] == "failed" and failed["session"] is None

    monkeypatch.setattr(claims, "_now", lambda: NOW + timedelta(days=1))
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: pytest.fail(f"must not query status for {eid}"))
    monkeypatch.setattr(seats, "start_seat", real_start_seat)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=True), env.cfg) == 0
    runs = claims._previous_runs(env.cfg)
    assert len(runs) == 2
    assert runs[0]["state"] == "running"
    assert runs[0]["session"] == "cc-12345678-1234-1234-1234-123456789abc"


@pytest.mark.parametrize("prior_state", ["failed", "starting", "finished"])
def test_non_running_previous_run_skips_status_even_with_legacy_session(env, monkeypatch, prior_state):
    """Covers existing row CW-20261212-132539 (state='failed' + legacy session_id) and other non-running states."""
    import oc_claude

    run_config(env)
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run(
            "CW-20261201-123000", state="finished",
            started_at_ms=int((NOW - timedelta(days=2)).timestamp() * 1000),
            session_id="cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            summary={"until": int((NOW - timedelta(days=2)).timestamp() * 1000)},
        )
        # A day back: finished before this claims day began (12:30 UTC), so the done-today check passes it.
        claims_store.create_run(
            "CW-20261202-110000", state=prior_state,
            started_at_ms=int((NOW - timedelta(days=1)).timestamp() * 1000),
            session_id="cc-81024e4a-5a2d-44a9-8dca-cb52283e0b2d",
            summary={"until": int((NOW - timedelta(days=1)).timestamp() * 1000)},
            error="Max quota guard refused" if prior_state == "failed" else None,
        )
        if prior_state in ("failed", "finished"):
            claims_store.update_run(
                "CW-20261202-110000",
                finished_at_ms=int((NOW - timedelta(days=1)).timestamp() * 1000) + 2000,
            )
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: pytest.fail(f"must not query status for {prior_state} {eid}"))
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=True), env.cfg) == 0
    runs = claims._previous_runs(env.cfg)
    assert len(runs) == 3
    assert runs[0]["state"] == "running"
    assert runs[0]["session"] == "cc-12345678-1234-1234-1234-123456789abc"
    assert len(calls) == 1


def test_finished_today_exits_at_once_without_status_or_ingest(env, monkeypatch, capsys):
    """The hourly timer's first question: a run finished since 12:30 UTC means nothing to do."""
    import oc_claude

    run_config(env)
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run("CW-20261201-123000", state="finished",
                                started_at_ms=int((NOW - timedelta(hours=23, minutes=30)).timestamp() * 1000),
                                summary={"until": int((NOW - timedelta(hours=23, minutes=30)).timestamp() * 1000)})
        claims_store.update_run("CW-20261201-123000", finished_at_ms=int(
            (NOW - timedelta(hours=23, minutes=15)).timestamp() * 1000))
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: pytest.fail("a finished day asks the shared reader nothing"))
    monkeypatch.setattr(claims, "_ingest", lambda *_: pytest.fail("a finished day must skip ingest"))
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=False), env.cfg) == 0
    assert "already finished today" in capsys.readouterr().out
    assert len(claims._previous_runs(env.cfg)) == 1

    # An operator's explicit --since still runs on a finished day.
    monkeypatch.setattr(claims, "_ingest", lambda levels: None)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=True, json=True), env.cfg) == 0
    assert len(calls) == 1

    # The next claims day (from 12:30 UTC) starts again.
    monkeypatch.setattr(claims, "_now", lambda: NOW + timedelta(minutes=31))
    capsys.readouterr()
    claims_store = ClaimsStore(env.cfg["claims_db_path"])
    claims_store.update_run(claims._previous_runs(env.cfg)[0]["run"], state="finished",
                            finished_at_ms=int((NOW + timedelta(minutes=10)).timestamp() * 1000))
    claims_store.close()
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=False), env.cfg) == 0
    assert "already finished today" not in capsys.readouterr().out
    assert len(calls) == 2


@pytest.mark.parametrize(("session", "turn"), [
    ("cc-busy", seat_turn.TurnEnd("done", owner="host")),
    ("ses_busy", seat_turn.TurnEnd("running")),
    ("ses_waiting", seat_turn.TurnEnd("waiting")),
])
def test_running_under_an_hour_exits_zero_without_ingest_or_new_run(env, monkeypatch, capsys, session, turn):

    run_config(env)
    running_run(env, started=NOW - timedelta(minutes=59), session=session)
    seen = []
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: seen.append(eid) or turn)
    monkeypatch.setattr(claims, "_ingest", lambda *_: pytest.fail("a working run must skip ingest"))
    closes, notices = fake_close_and_notice(monkeypatch)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=False), env.cfg) == 0
    assert "still working, 59 minutes in" in capsys.readouterr().out
    assert len(claims._previous_runs(env.cfg)) == 1 and not closes and not notices
    assert seen == [session]


@pytest.mark.parametrize("gone", ["owner", "not_found", "opencode"])
def test_running_status_error_holds_and_gone_session_is_failed_noticed_and_redone(env, monkeypatch, capsys, gone):
    import oc_claude
    from claude_headless.errors import EXECUTION_NOT_FOUND
    from oc_backend import SeatError

    run_config(env)
    running_run(env, started=NOW - timedelta(minutes=10))

    # A host that cannot answer is not a gone session: exit 3, nothing marked, nothing started.
    seen = []

    def broken_status(eid):
        seen.append(eid)
        return seat_turn.TurnEnd("unknown", reasons=("the shared reader did not answer",))

    monkeypatch.setattr(seat_turn, "turn_end", broken_status)
    closes, notices = fake_close_and_notice(monkeypatch)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=False), env.cfg) == 3
    assert seen == ["cc-live-run"]
    assert "Claim-writer status failed" in capsys.readouterr().out
    assert [run["state"] for run in claims._previous_runs(env.cfg)] == ["running"]

    # The host's own answer that the session is gone: failed, one notice, a new run over the same days.
    def gone_status(eid):
        if gone == "owner":
            return seat_turn.TurnEnd("done", owner="gone")
        if gone == "opencode":
            return seat_turn.TurnEnd("gone")
        raise SeatError(f"no Claude session {eid} on the host", code=EXECUTION_NOT_FOUND)

    monkeypatch.setattr(seat_turn, "turn_end", gone_status)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=True), env.cfg) == 0
    runs = claims._previous_runs(env.cfg)
    assert [run["state"] for run in runs] == ["running", "failed"] and len(calls) == 1 and not closes
    assert "gone without finishing" in runs[1]["error"]
    assert runs[1]["finished_at"] == int(NOW.timestamp() * 1000)
    assert [notice["key"] for notice in notices] == ["oc-mem-claims:CW-20261202-110000"]
    assert runs[0]["since"] == int((NOW - timedelta(days=1)).timestamp() * 1000)


def test_running_past_the_hour_is_closed_failed_noticed_and_its_days_redone(env, monkeypatch):
    import oc_claude

    run_config(env)
    t_3d = int((NOW - timedelta(days=3)).timestamp() * 1000)
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run("CW-20261129-123000", state="finished", started_at_ms=t_3d, summary={"until": t_3d})
        claims_store.update_run("CW-20261129-123000", finished_at_ms=t_3d + 1000)
    running_run(env, started=NOW - timedelta(minutes=61))
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: seat_turn.TurnEnd("running", owner="host"))
    closes, notices = fake_close_and_notice(monkeypatch)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=True), env.cfg) == 0
    assert closes == [{"sid": "cc-live-run", "force": True,
                       "decider": {"kind": "dan", "ref": "M-6903 claims one-hour cutoff", "attested": False}}]
    runs = claims._previous_runs(env.cfg)
    assert [run["state"] for run in runs] == ["running", "failed", "finished"]
    assert runs[1]["error"] == "timed out: its session cc-live-run was closed 61 minutes after the run started"
    assert len(notices) == 1 and notices[0]["key"] == "oc-mem-claims:CW-20261202-110000"
    assert "CW-20261202-110000 timed out" in notices[0]["text"]
    # The killed run's days are redone: the window anchors on the newest finished run, not the killed one.
    assert runs[0]["since"] == t_3d and len(calls) == 1


def test_refused_close_starts_nothing_and_marks_nothing(env, monkeypatch, capsys):
    import oc_claude

    run_config(env)
    running_run(env, started=NOW - timedelta(hours=2))
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid: seat_turn.TurnEnd("running", owner="host"))
    closes, notices = fake_close_and_notice(monkeypatch, refused=True)
    monkeypatch.setattr(claims, "_ingest", lambda *_: pytest.fail("a refused close must start nothing"))
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=False), env.cfg) == 3
    assert "close of cc-live-run refused" in capsys.readouterr().out
    assert len(closes) == 1 and not notices
    assert [run["state"] for run in claims._previous_runs(env.cfg)] == ["running"]


@pytest.mark.parametrize(("previous_days", "expected_days"), [(0.2, 1), (3, 3), (10, 7)])
def test_default_window_clamps_to_one_through_seven_days(previous_days, expected_days):
    previous = {"state": "finished", "until": int((NOW - timedelta(days=previous_days)).timestamp() * 1000)}
    since, until = claims._window(None, previous, NOW)
    assert since == int((NOW - timedelta(days=expected_days)).timestamp() * 1000)
    assert until == int(NOW.timestamp() * 1000)
    assert claims._window("7d", previous, NOW)[0] == int((NOW - timedelta(days=7)).timestamp() * 1000)


def test_default_window_anchors_on_newest_finished_run():
    """Recorded-state rule: only a finished run anchors _window; starting/failed/running are covered again."""
    t_4d = int((NOW - timedelta(days=4)).timestamp() * 1000)
    t_3d = int((NOW - timedelta(days=3)).timestamp() * 1000)
    t_2d = int((NOW - timedelta(days=2)).timestamp() * 1000)
    t_1d = int((NOW - timedelta(days=1)).timestamp() * 1000)
    now_ms = int(NOW.timestamp() * 1000)

    # 1. failed newest row is skipped -> anchors on older finished row.
    assert claims._window(
        None,
        [{"state": "failed", "until": t_1d}, {"state": "finished", "until": t_3d}],
        NOW,
    ) == (t_3d, now_ms)

    # 2. starting newest row is skipped -> anchors on older finished row.
    assert claims._window(
        None,
        [{"state": "starting", "until": t_1d}, {"state": "finished", "until": t_3d}],
        NOW,
    ) == (t_3d, now_ms)

    # 3. an unfinished running row is skipped -> its window is covered again.
    assert claims._window(
        None,
        [{"state": "running", "until": t_2d}, {"state": "finished", "until": t_4d}],
        NOW,
    ) == (t_4d, now_ms)

    # 4. finished newest row is anchored on.
    assert claims._window(
        None,
        [{"state": "finished", "until": t_2d}, {"state": "finished", "until": t_4d}],
        NOW,
    ) == (t_2d, now_ms)

    # Only failed/starting rows -> falls back to default 1-day window.
    assert claims._window(
        None,
        [{"state": "failed", "until": t_3d}, {"state": "starting", "until": t_4d}],
        NOW,
    ) == (t_1d, now_ms)


@pytest.mark.parametrize(
    ("newest_state", "expected_days_back"),
    [
        ("failed", 3),    # skips failed -> anchors on older finished (3d ago)
        ("starting", 3),  # skips starting -> anchors on older finished (3d ago)
        ("running", 3),   # a gone running run is failed -> its days are redone from the older finished
        ("finished", 2),  # finished newest -> anchors on finished (2d ago)
    ],
)
def test_cmd_claims_run_default_window_uses_finished_anchor(
    env, monkeypatch, newest_state, expected_days_back,
):
    """End-to-end check on cmd_claims_run: only a finished run anchors the default window."""
    import oc_claude

    run_config(env)
    t_3d = int((NOW - timedelta(days=3)).timestamp() * 1000)
    t_2d = int((NOW - timedelta(days=2)).timestamp() * 1000)
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run(
            "CW-20261129-123000", state="finished",
            started_at_ms=t_3d, session_id="cc-old-finished",
            summary={"until": t_3d},
        )
        claims_store.update_run("CW-20261129-123000", finished_at_ms=t_3d + 1000)
        claims_store.create_run(
            "CW-20261130-132539", state=newest_state,
            started_at_ms=t_2d,
            session_id="cc-newest-run" if newest_state in ("running", "finished", "failed") else None,
            summary={"until": t_2d},
            error="Max quota guard refused" if newest_state == "failed" else None,
        )
        if newest_state in ("failed", "finished"):
            claims_store.update_run("CW-20261130-132539", finished_at_ms=t_2d + 1000)

    fake_close_and_notice(monkeypatch)
    if newest_state == "running":
        monkeypatch.setattr(oc_claude, "status", lambda eid: {"owner": "gone", "busy": False})
    else:
        monkeypatch.setattr(oc_claude, "status", lambda eid: pytest.fail(f"must not query status for {newest_state}"))
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since=None, no_wait=True, json=True), env.cfg) == 0
    newest = claims._previous_runs(env.cfg)[0]
    assert newest["state"] == "running"
    assert newest["since"] == int((NOW - timedelta(days=expected_days_back)).timestamp() * 1000)
    assert newest["until"] == int(NOW.timestamp() * 1000)


def test_finish_counts_real_batches_and_horizon_receipt(env, monkeypatch, capsys):
    run_config(env)
    calls = []
    fake_launcher(monkeypatch, calls)
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=True, json=True), env.cfg) == 0
    run = claims._previous_runs(env.cfg)[0]["run"]
    capsys.readouterr()
    assert add(env, draft(), draft(quotes=[{"ref": REF, "text": "A bad invented quotation here."}]), run=run) == 1
    assert add(env, draft(supersedes=["CLM-20261202-001"]), run=run) == 0
    assert claims.cmd_claims_horizon(Namespace(run=run, json=True), env.cfg) == 0
    horizon = env.repo.head()
    assert claims.cmd_claims_finish(Namespace(run=run, json=True), env.cfg) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert data["state"] == "finished"
    assert data["finished_at"] == int(NOW.timestamp() * 1000)
    assert data["counts"] == {"written": 2, "refused": 1, "superseded": 1, "topics": ["audits-and-findings"]}
    assert data["horizon_commit"] == horizon
    assert len(data["batches"]) == 2


def test_run_wait_continues_only_running_and_prints_finished_summary(env, monkeypatch):
    import oc_claude

    run_config(env)
    calls, waits = [], []
    fake_launcher(monkeypatch, calls)

    def wait(eid, **kwargs):
        waits.append(eid)
        if len(waits) == 1:
            return 2
        run = claims._previous_runs(env.cfg)[0]["run"]
        assert claims.cmd_claims_finish(Namespace(run=run, json=True), env.cfg) == 0
        return 0

    monkeypatch.setattr(oc_claude, "wait", wait)
    assert claims.cmd_claims_run(Namespace(store=env.db, since="1d", no_wait=False, json=True), env.cfg) == 0
    assert len(waits) == 2


def test_ingest_tolerates_only_unbuilt_a2(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return Namespace(returncode=1, stdout='ingest L1: {"documents": 10}\n'
                         'ingest L2: not built yet (piece A2)\ningest finished in 1 s\n', stderr="")

    monkeypatch.setattr(claims.subprocess, "run", run)
    claims._ingest("1,2")
    assert calls[0][0] == ["bash", str(claims.REPO / "scripts/oc.sh"), "mem", "ingest",
                           "--levels", "1,2", "--no-embed"]
    assert calls[0][1]["timeout"] == 3600
    monkeypatch.setattr(claims.subprocess, "run", lambda *a, **kw: Namespace(
        returncode=1, stdout="ingest L2: not built yet (piece A2)\ningest failed: broken reader", stderr=""))
    with pytest.raises(RuntimeError, match="broken reader"):
        claims._ingest("1,2")


# WO-A1/WO-A2 remediation: cross-file supersession import and Group P restore identity.
def legacy_claim(**fields):
    """One committed legacy claim record; the strict importer owns every validation decision."""
    return {
        "id": "CLM-20261201-001", "heading": "An older rule in the later topic file",
        "body": "The later topic file keeps this statement until a newer claim replaces it.",
        "kind": "rule", "scope": "standing", "state": "active",
        "said_at": "2026-12-01T12:00:00Z", "programs": ["[ap:31RYU5]"],
        "quotes": [], "supersedes": [],
        **fields,
    }


def legacy_topic(slug, *records):
    title = slug.replace("-", " ").title()
    return formats.render_topic_file({
        "title": title, "header": f"> {title}, rendered from the claims store.",
        "claims": list(records)})


def commit_claims(env, files, message="Legacy claims fixture"):
    with env.repo.bulk():
        for path, text in files.items():
            env.repo.write(path, text.encode("utf-8"))
        env.repo.add(sorted(files))
        env.repo.commit(message + "\n")


def test_import_supersession_across_topic_files_commits_every_link(env):
    """An alphabetically earlier topic file may supersede a later file's claim, atomically."""
    older = legacy_claim(topic="zz-older")
    newer = legacy_claim(id="CLM-20261202-001", topic="aa-newer",
                         heading="The newer rule replaces the old one",
                         supersedes=[older["id"]])
    commit_claims(env, {
        "memory/claims/aa-newer.md": legacy_topic("aa-newer", newer),
        "memory/claims/zz-older.md": legacy_topic("zz-older", older),
    })
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        imported = claims_store.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        assert imported["claims"] == 2 and imported["runs"] == 0
        states = {row["claim_id"]: row["state"] for row in claims_store.db.execute(
            "SELECT claim_id, state FROM mem_claims")}
        assert states == {older["id"]: "active", newer["id"]: "active"}
        links = [tuple(row) for row in claims_store.db.execute(
            "SELECT claim_id, superseded_claim_id FROM mem_claim_supersedes")]
        assert links == [(newer["id"], older["id"])]
        assert claims_store.meta()["imported_from_git_sha"] == env.repo.head()


def test_import_refuses_a_dangling_supersession_before_writing_any_row(env):
    """A superseded id outside the staged corpus fails by file and line with zero rows committed."""
    dangling = legacy_claim(topic="aa-newer", supersedes=["CLM-20261203-004"])
    commit_claims(env, {"memory/claims/aa-newer.md": legacy_topic("aa-newer", dangling)})
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        with pytest.raises(ValueError) as caught:
            claims_store.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        message = str(caught.value)
        assert "memory/claims/aa-newer.md:" in message
        assert "unknown superseded claim id: 'CLM-20261203-004'" in message
        assert message.split("aa-newer.md:", 1)[1].split(":", 1)[0].isdigit()
        for table in ("mem_claim_topics", "mem_claims", "mem_claim_quotes",
                      "mem_claim_programs", "mem_claim_supersedes"):
            assert claims_store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert claims_store.meta()["imported_from_git_sha"] is None


def _group_p_catalog(tmp_path):
    """The real Group P declaration (restore marker included) over pytest's private home."""
    from backup import catalog as backup_catalog

    value = json.loads((Path(__file__).resolve().parent.parent / "config/backup.json")
                       .read_text(encoding="utf-8"))
    value.update(home=str(tmp_path / "home"), local_root=str(tmp_path / "vault"),
                 state_dir=str(tmp_path / "backup-state"), library_root=None,
                 decisions_dir=str(tmp_path / "decisions"), stage_reserve_bytes=0)
    value["groups"] = {group: value["groups"][group] for group in ("P", "M")}
    (tmp_path / "home").mkdir(exist_ok=True)
    path = tmp_path / "backup-config.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return backup_catalog.load_catalog(path, Path(value["decisions_dir"]))


def _pack_group_p(catalog, claims_path, vault, zones, name):
    """A real online snapshot, packed under a clean snapshot receipt as the backup engine leaves it."""
    snapshot = vault.sqlite_snapshot(claims_path, "P", catalog, zones["stage"])
    assert snapshot["quick_check"] == "ok"
    staged = Path(snapshot["staged"])
    folder = zones["snapshots"].container / name
    folder.mkdir()
    packed = folder / "P.sqlite3.gz"
    with gzip.open(packed, "wb") as sink:
        sink.write(staged.read_bytes())
    checksum = hashlib.sha256(packed.read_bytes()).hexdigest()
    entry = {"status": "ok", "held_in": name, "mode": "packed", "kind": "sqlite",
             "bytes": staged.stat().st_size,
             "packed": [{"file": packed.name, "sha256": checksum,
                         "bytes": packed.stat().st_size}]}
    (folder / "receipt.json").write_text(json.dumps({
        "groups": {"P": entry}, "checksums": {packed.name: checksum},
        "started_at": "2026-12-11T12:00:00Z"}), encoding="utf-8")
    assert vault.guarded_delete(staged, zones["stage"], catalog) is True
    return name


def test_group_p_restore_rotates_identity_and_level_four_rebuilds(env, tmp_path, monkeypatch):
    """Restored claims.sqlite3 gets a fresh store_id; even a seq that caught up again rebuilds L4."""
    from backup import vault
    from memory import l45_files

    catalog = _group_p_catalog(tmp_path)
    marker = catalog.home / ".local/state/opencode-companion/memory/claims-restore-marker.json"
    declared = catalog.groups["P"].restore
    assert declared["restore_marker"] == (
        ".local/state/opencode-companion/memory/claims-restore-marker.json")
    claims_path = catalog.home / ".local/state/opencode-companion/memory/claims.sqlite3"
    cfg = {**env.cfg, "claims_db_path": str(claims_path)}
    now_ms = int(NOW.timestamp() * 1000)

    def draft(heading):
        return {"topic_title": "Restore checks",
                "topic_header": "The claims a restored copy must reconcile.",
                "claim": {"topic": "restore-checks", "heading": heading, "kind": "rule",
                          "scope": "standing", "said_at": "2026-12-02T12:00:00Z",
                          "quotes": [], "programs": [], "supersedes": []}}

    with ClaimsStore(claims_path) as claims_store:
        seeded = claims_store.add_claims([draft("Claim C before the backup")],
                                         day="20261202", now_ms=now_ms)
        assert [item["state"] for item in seeded["accepted"]] == ["active"]
        claim_c = seeded["accepted"][0]["id"]
        identity_before = claims_store.meta()["store_id"]

    vault.init_vaults(catalog)
    zones = vault.zones(catalog)
    name = _pack_group_p(catalog, claims_path, vault, zones, "20261211T1200Z-6h-claims")

    with ClaimsStore(claims_path) as claims_store:
        added = claims_store.add_claims([draft("Claim D after the backup")],
                                        day="20261202", now_ms=now_ms + 1)
        claim_d = added["accepted"][0]["id"]
        assert claim_d != claim_c and claims_store.meta()["seq"] == 2
        assert claims_store.meta()["store_id"] == identity_before

    args = Namespace(store=env.db, full=False, now_ms=now_ms)
    first = l45_files.ingest_claims(args, cfg)
    assert first["mode"] == "rebuild" and first["documents"] == 2
    watermark = store.get_watermark(env.db, "l4_claims")
    assert watermark["store_id"] == identity_before and watermark["cursor_int"] == 2

    monkeypatch.setattr(vault, "owner_running", lambda *args, **kwargs: [])
    restored = vault.restore_in_place(catalog, "P", name, now=NOW)
    assert restored["quick_check"] == restored["quick_check_in_place"] == "ok"
    assert Path(restored["restore_marker"]) == marker
    pending = json.loads(marker.read_text(encoding="utf-8"))
    assert pending["group"] == "P" and pending["consumed_at"] is None

    with ClaimsStore(claims_path) as claims_store:
        identity_after = claims_store.meta()["store_id"]
        assert identity_after != identity_before
        assert claims_store.meta()["seq"] == 1  # the restored copy holds claim C alone
        assert claims_store.get_claim(claim_d) is None
        revoked = claims_store.revoke_claim(
            claim_c, revoked_at="2026-12-02T13:00:00Z",
            reason="Restored-copy reconciliation check.", now_ms=now_ms + 2)
        assert revoked["state"] == "revoked"
        assert claims_store.meta()["seq"] == 2  # caught back up with the old watermark
    consumed = json.loads(marker.read_text(encoding="utf-8"))
    assert consumed["consumed_at"] is not None
    assert marker.stat().st_mode & 0o777 == 0o600

    second = l45_files.ingest_claims(args, cfg)
    assert second["mode"] == "rebuild"
    docs = {row["key"]: row["adjudication_state"] for row in env.db.execute(
        "SELECT key, adjudication_state FROM docs WHERE level=4")}
    assert docs["claim:" + claim_c] == "revoked"
    assert "claim:" + claim_d not in docs
    watermark = store.get_watermark(env.db, "l4_claims")
    assert watermark["store_id"] == identity_after and watermark["cursor_int"] == 2
