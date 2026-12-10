"""The label grammar every steer carries (oc_steer.compose · voice · compose_manager), offline: each sender row composed,
then parsed back through the one App regex (LABEL_HEAD at the start, LABEL_TAIL at the end) and through History's
reader (oc_claude_view.queued_message), so the Manager App, History and the senders can never drift apart. Labels written
with the older non-ruling verb `asks` still parse, as non-ruling messages from the same senders."""
import time
import pytest
from types import SimpleNamespace

import oc_claude_view
import oc_managers
import oc_steer
from fixtures.w1_fixtures import plant_heartbeat

TEXT = "Hold the second wave until the audit lands."
CID = "cc-1234abcd-0000-4000-8000-000000000001"


def who(record, backend="claude"):
    return oc_managers.identity_of({"conversation": CID, "backend": backend, "manager": False, "numbers": []}, record)


CONDUCTOR = who({"role": "conductor", "program": "[ap:PROG01]", "labels": {"registry_n": 20}})
WORKER = who({"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]"})
LEAD = who({"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK02]", "labels": {"seat_role": "lead"}})
HELPER = who({"role": "helper", "socket": "[ap:HELP01]", "parent": "cc-lead0001"})
FORK = who({"role": "worker", "labels": {"kind": "fork", "manager_session": "261"}})
ADHOC = oc_managers.identity_of({"conversation": "ses_adhoc00000000000001", "backend": "opencode", "manager": False,
                                 "numbers": []}, {"id": "ses_adhoc00000000000001", "agent": "build"})
MANAGER = {"conversation": "cc-mgr", "backend": "claude", "manager": True, "numbers": ["261"], "kind": "manager"}
UNKNOWN = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


def program_message(sender, rules, nnn="261", under=None, to_worker=False, text=TEXT):
    v = oc_steer.voice(sender, rules, nnn, under, to_worker=to_worker)
    return oc_steer.compose(text, rules, nnn, worker_reminder=to_worker, sender=v["sender"], under=v["under"],
                            reply=v["reply"], reminder=v["reminder"])


ROWS = [  # (message, sender, kind, under, dan, reply)
    (program_message(MANAGER, True), None, None, None, "rules", None),
    # Compose the numbered grammar here; routing reads inbox coverage and is tested under the per-test fixture.
    (oc_steer.compose(TEXT, False, "261", sender="Manager-Session-261", reply="oc.sh steer --manager 261"),
     "Manager-Session-261", "writes", None, None, "oc.sh steer --manager 261"),
    (program_message(MANAGER, False, to_worker=True), "Manager-Session-261", "writes", None, None, None),
    (program_message(MANAGER, True, nnn="261-a", under="[ap:9YT8P2]"), "Manager-Session-261-a", "rules",
     "[ap:9YT8P2]", None, "oc.sh steer --manager 261-a"),
    (program_message(UNKNOWN, False), None, None, None, "writes", None),
    (program_message(FORK, True), None, None, None, "rules", None),
    (program_message(FORK, False), "session cc-1234abcd", "writes", None, None, None),
    (program_message(CONDUCTOR, False), "Conductor -020 of [ap:PROG01]", "writes", None, None,
     'oc.sh steer "program:[ap:PROG01]"'),
    (program_message(CONDUCTOR, True, to_worker=True), "Conductor -020 of [ap:PROG01]", "rules", None, None,
     'oc.sh steer "program:[ap:PROG01]"'),
    (program_message(WORKER, False), "worker on [ap:SOCK01]", "writes", None, None,
     'oc.sh steer "socket:[ap:SOCK01]"'),
    (program_message(LEAD, True, to_worker=True), "lead seat on [ap:SOCK02]", "rules", None, None,
     'oc.sh steer "socket:[ap:SOCK02]"'),
    (program_message(HELPER, False), "helper on [ap:HELP01]", "writes", None, None,
     'oc.sh steer "socket:[ap:HELP01]"'),
    (oc_steer.compose_manager(TEXT, False, "260-a"), "Manager-Session-260-a", "writes", None, None,
     "oc.sh steer --manager 260-a"),
    (oc_steer.compose_manager(TEXT, True, "260"), None, None, None, "rules", "oc.sh steer --manager 260"),
    (oc_steer.compose_manager(TEXT, True, "260-a", under="[ap:9YT8P2]"), "Manager-Session-260-a", "rules",
     "[ap:9YT8P2]", None, "oc.sh steer --manager 260-a"),
    (oc_steer.compose_manager(TEXT, False, None, label=CONDUCTOR["label"], reply=CONDUCTOR["reply"]),
     "Conductor -020 of [ap:PROG01]", "writes", None, None, 'oc.sh steer "program:[ap:PROG01]"'),
    (oc_steer.compose_manager("line one\nline two", False, None, label=FORK["label"]), "session cc-1234abcd", "writes",
     None, None, None),
]


@pytest.mark.parametrize("message, sender, kind, under, dan, reply", ROWS)
def test_every_sender_row_round_trips_through_the_app_regex(message, sender, kind, under, dan, reply):
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert head and tail, message
    assert (head["sender"], head["kind"], head["under"], head["dan"]) == (sender, kind, under, dan), message
    assert tail["reply"] == reply, message
    if sender:
        assert tail["from"] == sender and "not Dan" in message and not message.startswith("Dan ")
    else:
        assert tail["relay"].startswith("Manager-Session-")
    body = message[head.end():tail.start()]
    assert ("line one\nline two" if "line one" in message else TEXT) in body
    assert oc_claude_view.queued_message({'type': 'attachment', 'attachment': {
        'type': 'queued_command', 'prompt': message}})['origin'] == "steer"


@pytest.mark.parametrize("message, sender, kind, under, dan, reply", ROWS)
def test_dans_words_are_read_off_the_label_head_alone(message, sender, kind, under, dan, reply):
    """Dan's words (the steer's default record, the report door's gather) are exactly the rows whose head is his."""
    assert oc_steer.dans_words(message) is bool(dan), message


def test_dans_words_never_takes_a_quote_or_an_older_verb_for_another_sender():
    quoted = oc_steer.compose('Dan rules: "Hold it."', False, "261", sender="Manager-Session-261")
    assert not oc_steer.dans_words(quoted) and not oc_steer.dans_words("") and not oc_steer.dans_words(None)
    assert oc_steer.dans_words(f"Dan asks: {TEXT} (relayed by Manager-Session-261)")     # the older verb is his too
    assert not oc_steer.dans_words(f"Inbox-005 rules, under [ap:9YT8P2]: {TEXT} (from Inbox-005, not Dan)")
    assert not oc_steer.dans_words(f"Seat allocator writes: {TEXT} (from Seat allocator, not Dan)")
    assert oc_steer.dans_words(f"Dan rules: {TEXT} (relayed by Manager-Session-261 via Inbox-005)")   # the inbox's relay


@pytest.mark.parametrize("caller, rules, under, expected, dan", [
    (MANAGER, False, None, True, False),
    (MANAGER, True, "[ap:DELEG1]", True, False),
    (MANAGER, True, None, True, True),
    (FORK, False, None, True, False),
    (FORK, True, None, True, True),
    (CONDUCTOR, False, None, False, False),
    (CONDUCTOR, True, None, False, False),
    (WORKER, False, None, False, False),
    (LEAD, False, None, False, False),
    (HELPER, False, None, False, False),
    (ADHOC, False, None, False, False),
    (UNKNOWN, False, None, True, True),
])
def test_default_record_uses_the_composed_head_and_known_fork_identity(caller, rules, under, expected, dan):
    args = SimpleNamespace(record=False)
    message = program_message(caller, rules, nnn="261-a", under=under)
    suffix = oc_steer._record_by_default(args, message, None, caller)
    assert args.record is expected and bool(suffix) is expected
    assert oc_steer.dans_words(message) is dan


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("forklift", [False, True])
def test_manager_forks_and_forklifts_use_the_existing_sender_identity(backend, forklift):
    caller = {"conversation": CID if backend == "claude" else "ses_fork1", "backend": backend, "manager": False}
    metadata = {"kind": "fork", "fork_source": "manager", "manager_session": "261-a",
                "forklift": forklift}
    record = {"role": "worker", "labels": metadata} if backend == "claude" else {
        "id": caller["conversation"], "metadata": metadata}
    sender = oc_managers.identity_of(caller, record)
    message = program_message(sender, False)
    assert oc_steer.manager_sent(message, sender) and not oc_steer.dans_words(message)
    # The same session-shaped head without the known fork identity is not a Manager.
    assert not oc_steer.manager_sent(message, {**sender, "fork": False})
    assert not oc_steer.manager_sent(message, {**sender, "label": "session someone_else"})
    conductor_fork = oc_managers.identity_of(caller, {
        **record, "labels" if backend == "claude" else "metadata": {**metadata, "fork_source": "conductor"}})
    assert not oc_steer.manager_sent(program_message(conductor_fork, False), conductor_fork)


@pytest.mark.parametrize("sender", ["Seat allocator", "Inbox-005", "Standing seats", "Sentinel tripwire",
                                   "Conductor -020 of [ap:PROG01]", "session cc-other"])
def test_default_record_never_guesses_from_body_text_or_an_automations_calling_manager(sender):
    message = oc_steer.compose('Manager-Session-261 writes: Dan rules: "Carry on."', False, None, sender=sender)
    args = SimpleNamespace(record=False)
    assert not oc_steer.manager_sent(message, MANAGER)
    assert oc_steer._record_by_default(args, message, None, MANAGER) == "" and not args.record


@pytest.mark.parametrize("manager, standing", [(None, True), ({"target": "261"}, False)])
def test_default_record_keeps_existing_non_program_target_policy(manager, standing):
    args = SimpleNamespace(record=False, standing_page=standing)
    assert oc_steer._record_by_default(args, program_message(MANAGER, False), manager, MANAGER) == ""
    assert not args.record
    args.record = True
    assert oc_steer._record_by_default(args, program_message(CONDUCTOR, False), manager, CONDUCTOR) == " · --record"


def test_the_exact_strings():
    assert program_message(MANAGER, True) == f"Dan rules: {TEXT} (relayed by Manager-Session-261)"
    assert program_message(CONDUCTOR, False) == (f"Conductor -020 of [ap:PROG01] writes: {TEXT} (from Conductor -020 of "
                                                 '[ap:PROG01], not Dan; reply with oc.sh steer "program:[ap:PROG01]")')
    assert program_message(MANAGER, True, nnn="261-a", under="[ap:9YT8P2]") == (
        f"Manager-Session-261-a rules, under [ap:9YT8P2]: {TEXT} (from Manager-Session-261-a, not Dan; reply with "
        "oc.sh steer --manager 261-a)")
    assert program_message(CONDUCTOR, True, to_worker=True) == (
        f"Conductor -020 of [ap:PROG01] rules: {TEXT}\n\n{oc_steer.OWNER_REMINDER}\n(from Conductor -020 of "
        '[ap:PROG01], not Dan; reply with oc.sh steer "program:[ap:PROG01]")')
    assert program_message(WORKER, False) == (
        f"worker on [ap:SOCK01] writes: {TEXT} (from worker on [ap:SOCK01], not Dan; reply with "
        'oc.sh steer "socket:[ap:SOCK01]")')
    assert program_message(MANAGER, False, to_worker=True) == (
        f"Manager-Session-261 writes: {TEXT}\n\n{oc_steer.WORKER_REMINDER}\n(from Manager-Session-261, not Dan)")
    assert program_message(UNKNOWN, False) == f"Dan writes: {TEXT} (relayed by Manager-Session-261)"


OLD = [  # labels composed before `writes`: in session histories, records and running sessions' chats
    (f"Manager-Session-261 asks: {TEXT} (from Manager-Session-261, not Dan; reply with oc.sh steer --manager 261)",
     "Manager-Session-261", "asks", None, "oc.sh steer --manager 261"),
    (f'Conductor -059 of [ap:6MU3WV] asks: {TEXT} (from Conductor -059 of [ap:6MU3WV], not Dan; reply with oc.sh '
     'steer "[ap:6MU3WV]")', "Conductor -059 of [ap:6MU3WV]", "asks", None, 'oc.sh steer "[ap:6MU3WV]"'),
    (f"worker on [ap:SOCK01] asks: line one\nline two\n\n(from worker on [ap:SOCK01], not Dan; reply with oc.sh steer "
     '"[ap:PROG01]" --sid cc-1234abcd)', "worker on [ap:SOCK01]", "asks", None,
     'oc.sh steer "[ap:PROG01]" --sid cc-1234abcd'),
    (f"session cc-1234abcd asks: {TEXT} (from session cc-1234abcd, not Dan)", "session cc-1234abcd", "asks", None, None),
    (f"Dan asks: {TEXT} (relayed by Manager-Session-238)", None, None, "asks", None),
]


@pytest.mark.parametrize("message, sender, kind, dan, reply", OLD)
def test_older_asks_labels_still_parse_as_non_ruling(message, sender, kind, dan, reply):
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert head and tail, message
    assert (head["sender"], head["kind"], head["dan"]) == (sender, kind, dan), message
    assert "rules" not in (head["kind"], head["dan"]) and tail["reply"] == reply
    assert oc_claude_view.queued_message({'type': 'attachment', 'attachment': {
        'type': 'queued_command', 'prompt': message}})['origin'] == "steer"


def test_history_still_reads_dan_s_own_messages_as_his():
    for text in ("slow down, please", "Dan said: carry on", "Conductor said hi", "worker on it: asks: x",
                 "worker on it: writes: x", "Dan wrote: carry on"):
        assert oc_claude_view.queued_message({'type': 'attachment', 'attachment': {
            'type': 'queued_command', 'prompt': text}})['origin'] == "queued"


def test_who_may_rule_whom():
    refuse = oc_steer.rules_refusal
    assert refuse(MANAGER, "[ap:OTHER1]") is None and refuse(UNKNOWN, "[ap:OTHER1]") is None
    assert refuse(FORK, "[ap:OTHER1]") is None                                  # relays Dan's ruling, as its Manager
    assert refuse(ADHOC, "[ap:PROG01]") == ("only a Manager may relay a ruling of Dan's, and session "
                                            "ses_adhoc00000000000001 is not a Manager: send it as a message instead "
                                            "(--asks)")
    assert refuse(CONDUCTOR, "[ap:PROG01]") is None
    assert "its own program's sessions" in refuse(CONDUCTOR, "[ap:OTHER1]")
    assert "its own program's sessions" in refuse(CONDUCTOR, "[ap:PROG01]", target_program="[ap:OTHER1]")
    assert refuse(WORKER, "[ap:PROG01]", target_parent=CID) is None             # its own helper
    assert "rules no one but its own helper" in refuse(WORKER, "[ap:PROG01]", target_parent="cc-someone")
    assert 'ask "[ap:PROG01]" --max 540' in refuse(LEAD, "[ap:PROG01]")
    assert "a helper rules no one" in refuse(HELPER, "[ap:PROG01]")


def test_only_a_manager_its_fork_or_dan_s_own_terminal_relays_dan_s_ruling():
    assert (FORK["kind"], FORK["fork"], ADHOC["kind"], ADHOC["fork"]) == ("session", True, "session", False)
    for relays in (MANAGER, FORK, UNKNOWN):
        assert oc_steer.voice(relays, True, "261")["sender"] is None            # `Dan rules: … (relayed by …)`
    assert oc_steer.voice(ADHOC, True, "261")["sender"] == ADHOC["label"]      # never Dan's (and refused: above)
    assert oc_steer.voice(ADHOC, False, "261")["sender"] == ADHOC["label"]


@pytest.mark.parametrize("caller", [UNKNOWN, CONDUCTOR, MANAGER, WORKER, FORK])
def test_allocator_voice_is_its_own_from_every_caller(caller):
    v = oc_steer.voice(caller, False, None, allocator=True)
    assert (v["sender"], v["under"], v["reply"]) == ("Seat allocator", None, None)
    assert oc_steer.compose(TEXT, False, None, sender=v["sender"], reply=v["reply"]) == (
        f"Seat allocator writes: {TEXT} (from Seat allocator, not Dan)")


@pytest.mark.parametrize("text", [TEXT, "line one\nline two"])
def test_allocator_label_round_trips_through_readers(text):
    import oc_ask
    import oc_history
    message = f"Seat allocator writes: {text}" + ("\n\n" if "\n" in text else " ") + "(from Seat allocator, not Dan)"
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert head and tail
    assert (head["sender"], head["kind"], head["dan"], tail["from"], tail["relay"], tail["reply"]) == (
        "Seat allocator", "writes", None, "Seat allocator", None, None)
    record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": message}}
    assert oc_history.queued_message(record) == oc_claude_view.queued_message(record) == {
        "text": message, "origin": "steer", "source_uuid": None}
    assert oc_ask.question_of(message) == message


def test_allocator_history_origin_is_a_steer_not_a_relay_or_human_input():
    import oc_history
    message = "Seat allocator writes: carry on (from Seat allocator, not Dan)"
    record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": message}}
    assert oc_history.queued_message(record)["origin"] == "steer"


def test_allocator_rules_cli_is_refused_in_one_plain_line(monkeypatch, capsys):
    import sys
    monkeypatch.setattr(sys, "argv", ["oc.sh steer", "[ap:PROG01]", "--allocator", "--rules", "--file", "-"])
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *_: pytest.fail("must refuse before reading input"))
    monkeypatch.setattr(oc_steer, "identify", lambda: pytest.fail("must refuse before caller lookup"))
    with pytest.raises(SystemExit) as error:
        oc_steer.main()
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == "REFUSED: --allocator cannot use --rules; the Seat allocator never speaks for Dan. Nothing sent.\n"
    assert captured.err == ""


# ------------------------------------------------------------------------------------ the inbox agent (oc_inbox_agent)

INBOX_WHO = {**ADHOC, "kind": "inbox", "label": "Inbox-001", "reply": "oc.sh steer --manager", "program": None,
             "socket": "[ap:INBX01]"}


def relay_message(kind, under=None, to_worker=False):
    """One line of a primary's batch reply as the inbox agent fans it out (oc_inbox_agent.relay_send → voice relay)."""
    relay = {"number": "306", "via": "Inbox-001", "dan": kind == "dan", "under": under}
    rules = kind != "writes"
    v = oc_steer.voice(INBOX_WHO, rules, "306", under, to_worker=to_worker, relay=relay)
    return oc_steer.compose(TEXT, rules, "306", worker_reminder=to_worker, sender=v["sender"], under=v["under"],
                            reply=v["reply"], reminder=v["reminder"], via=v.get("via"))


RELAYS = [  # (message, sender, kind, under, dan, reply)
    (relay_message("writes"), "Manager-Session-306", "writes", None, None, "oc.sh steer --manager"),
    (relay_message("rules", "[ap:9YT8P2]"), "Manager-Session-306", "rules", "[ap:9YT8P2]", None,
     "oc.sh steer --manager"),
    (relay_message("dan"), None, None, None, "rules", None),
    (relay_message("writes", to_worker=True), "Manager-Session-306", "writes", None, None, None),
]


@pytest.mark.parametrize("message, sender, kind, under, dan, reply", RELAYS)
def test_primary_words_relayed_by_the_inbox_record_without_becoming_dans_words(message, sender, kind, under, dan, reply):
    args = SimpleNamespace(record=False)
    assert oc_steer._record_by_default(args, message, None, INBOX_WHO)
    assert args.record and oc_steer.dans_words(message) is bool(dan)


@pytest.mark.parametrize("message, sender, kind, under, dan, reply", RELAYS)
def test_a_relay_keeps_the_primarys_own_head_and_names_the_inbox_in_its_tail(message, sender, kind, under, dan, reply):
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert head and tail, message
    assert (head["sender"], head["kind"], head["under"], head["dan"]) == (sender, kind, under, dan), message
    assert tail["reply"] == reply and (tail["via"] or tail["rvia"]) == "Inbox-001", message
    if sender:
        assert tail["from"] == sender and "not Dan" in message
    else:
        assert tail["relay"] == "Manager-Session-306"
    assert oc_claude_view.queued_message({'type': 'attachment', 'attachment': {
        'type': 'queued_command', 'prompt': message}})['origin'] == "steer"


def test_the_relay_exact_strings():
    assert relay_message("writes") == (f"Manager-Session-306 writes: {TEXT} (from Manager-Session-306 via Inbox-001, "
                                       "not Dan; reply with oc.sh steer --manager)")
    assert relay_message("rules", "[ap:9YT8P2]") == (
        f"Manager-Session-306 rules, under [ap:9YT8P2]: {TEXT} (from Manager-Session-306 via Inbox-001, not Dan; "
        "reply with oc.sh steer --manager)")
    assert relay_message("dan") == f"Dan rules: {TEXT} (relayed by Manager-Session-306 via Inbox-001)"


def test_the_inbox_agent_speaks_as_itself():
    v = oc_steer.voice(INBOX_WHO, False, None)
    own = oc_steer.compose(TEXT, False, None, sender=v["sender"], reply=v["reply"])
    assert own == f"Inbox-001 writes: {TEXT} (from Inbox-001, not Dan; reply with oc.sh steer --manager)"
    batch = oc_steer.compose_manager(TEXT, False, None, label="Inbox-001", reply=None)   # answered in the primary's chat
    assert batch == f"Inbox-001 writes: {TEXT} (from Inbox-001, not Dan)"
    for message in (own, batch):
        head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
        assert (head["sender"], head["kind"], tail["from"], tail["via"]) == ("Inbox-001", "writes", "Inbox-001", None)
        assert oc_claude_view.queued_message({'type': 'attachment', 'attachment': {
            'type': 'queued_command', 'prompt': message}})['origin'] == "steer"


INBOX_CURRENT = {**INBOX_WHO, "inbox": {"session": INBOX_WHO["conversation"], "title": "Inbox-001",
                                        "page": "[ap:INBX01]", "current": True, "stopped": False}}


def inbox_ruling(text=TEXT, under="[ap:9YT8P2]"):
    v = oc_steer.voice(INBOX_CURRENT, True, None, under)
    return oc_steer.compose(text, True, None, sender=v["sender"], under=v["under"], reply=v["reply"],
                            reminder=v["reminder"])


def test_the_inbox_agent_rules_only_under_dans_standing_permission_and_only_while_current():
    refuse = oc_steer.rules_refusal
    assert oc_steer.INBOX_PERMISSION == "[ap:9YT8P2]"
    assert refuse(INBOX_CURRENT, "[ap:PROG01]", under="[ap:9YT8P2]") is None
    for under in (None, "[ap:OTHER1]"):                                   # any other --rules from it: refused
        why = refuse(INBOX_CURRENT, "[ap:PROG01]", under=under)
        assert why.startswith("Inbox-001 cannot rule here: it rules only under Dan's standing permission, --rules "
                              '--under "[ap:9YT8P2]"') and "Hold it for the batch" in why
    for past in ({"current": False, "stopped": False}, {"current": True, "stopped": True}, {}):
        why = refuse({**INBOX_CURRENT, "inbox": past}, "[ap:PROG01]", under="[ap:9YT8P2]")
        assert why.startswith("Inbox-001 cannot rule here: only the current inbox agent rules")
    assert refuse(INBOX_WHO, "[ap:PROG01]", under="[ap:9YT8P2]") is not None   # no registration read: refused
    v = oc_steer.voice(INBOX_CURRENT, True, None, "[ap:OTHER1]")
    assert (v["sender"], v["under"]) == ("Inbox-001", None)               # never labelled under another delegation
    assert "under Dan's standing permission" in oc_steer.voice(INBOX_CURRENT, True, None, "[ap:9YT8P2]")["kind"]


@pytest.mark.parametrize("text", [TEXT, "line one\nline two"])
def test_the_inbox_agents_ruling_round_trips_every_parser(text):
    import oc_ask
    import oc_history
    import usage_db_turns
    message = inbox_ruling(text)
    assert message == (f"Inbox-001 rules, under [ap:9YT8P2]: {text}" + ("\n\n" if "\n" in text else " ")
                       + "(from Inbox-001, not Dan; reply with oc.sh steer --manager)")
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert (head["sender"], head["kind"], head["under"], head["dan"]) == ("Inbox-001", "rules", "[ap:9YT8P2]", None)
    assert (tail["from"], tail["via"], tail["relay"], tail["reply"]) == ("Inbox-001", None, None,
                                                                         "oc.sh steer --manager")
    assert not message.startswith("Dan ") and "Manager-Session" not in message   # never Dan's, never the primary's
    record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": message}}
    assert oc_history.queued_message(record) == oc_claude_view.queued_message(record) == {
        "text": message, "origin": "steer", "source_uuid": None}
    assert oc_claude_view.STEER_HEAD.match(message)                      # the vocabulary History reads with
    m = usage_db_turns.LABEL_RX.match(message)
    assert m["sender"] == "Inbox-001" and m["verb"] == "rules"
    assert not hasattr(usage_db_turns, "_sender_kind")
    assert oc_ask.question_of(message) == message
    assert oc_steer.STEER_KINDS[head["kind"]] == "relay"                  # the send stamp's kind for a ruling


def test_a_primarys_reply_route_names_the_manager_on_duty_while_the_inbox_agent_covers():
    from engine.seats import Seats
    assert program_message(MANAGER, False).endswith("reply with oc.sh steer --manager 261)")
    seed = Seats.open()
    seed.hand_over("inbox", to="ses_inbox00000000000000001", page="[ap:INBX01]", tell=False)
    plant_heartbeat(seed.store, at=time.time())   # the keeper ran: the inbox reads starting, never W5's unknown
    seed.store.close()                             # its own handle closes: never a leaked descriptor
    assert oc_steer.voice(MANAGER, False, "261")["reply"] == "oc.sh steer --manager"
    assert oc_steer.voice(MANAGER, False, "261-a")["reply"] == "oc.sh steer --manager 261-a"   # a sub-session's own
    assert oc_steer.voice(MANAGER, True, "261")["reply"] is None                              # Dan's relay: none
    assert oc_steer.compose_manager(TEXT, False, "260").endswith("reply with oc.sh steer --manager 260)")   # Manager to Manager


def test_the_usage_ledger_reads_the_inbox_agent_as_its_own_sender():
    import oc_stamp
    import usage_db_turns
    stamp, warnings = oc_stamp.send_stamp(kind="steer", sender="Inbox-001", sender_kind="inbox")
    assert stamp["sender_kind"] == "inbox" and not warnings
    assert usage_db_turns.LABEL_RX.match(f"Inbox-001 writes: {TEXT} (from Inbox-001, not Dan)")["sender"] == "Inbox-001"


# ------------------------------------------------------------------------------------ Dan's words, the Manager's reading

ADDS = 'I read "the second wave" as units 4 to 6 only; the audit itself goes on.'


def test_the_managers_reading_rides_below_dans_words_under_its_own_label():
    v = oc_steer.voice(MANAGER, True, "261")
    assert oc_steer.compose(TEXT, True, "261", sender=v["sender"], reply=v["reply"], adds=ADDS) == (
        f"Dan rules: {TEXT}\n\nManager-Session-261 adds (its reading, not Dan's): {ADDS}\n\n"
        "(relayed by Manager-Session-261)")
    assert oc_steer.compose_manager(TEXT, True, "260-a", adds=ADDS) == (
        f"Dan rules: {TEXT}\n\nManager-Session-260-a adds (its reading, not Dan's): {ADDS}\n\n"
        "(relayed by Manager-Session-260-a; reply with oc.sh steer --manager 260-a)")
    assert oc_steer.compose(TEXT, True, "261", adds="  \n") == f"Dan rules: {TEXT} (relayed by Manager-Session-261)"
    own = oc_steer.compose(TEXT, True, None, sender="Conductor -020 of [ap:PROG01]", adds=ADDS)
    assert own == f"Conductor -020 of [ap:PROG01] rules: {TEXT}\n\n{ADDS}\n\n(from Conductor -020 of [ap:PROG01], not Dan)"


def relayed_with_adds(to_worker=False):
    """A primary's `(Dan rules)` batch line with its `(adds)` line, as the inbox agent fans it out."""
    relay = {"number": "306", "via": "Inbox-001", "dan": True, "under": None}
    v = oc_steer.voice(INBOX_WHO, True, "306", None, to_worker=to_worker, relay=relay)
    return oc_steer.compose(TEXT, True, "306", worker_reminder=to_worker, sender=v["sender"], under=v["under"],
                            reply=v["reply"], reminder=v["reminder"], via=v.get("via"), adds=ADDS)


@pytest.mark.parametrize("message, relay", [
    (oc_steer.compose(TEXT, True, "261", adds=ADDS), "Manager-Session-261"),
    (oc_steer.compose_manager(TEXT, True, "260", adds=ADDS), "Manager-Session-260"),
    (relayed_with_adds(), "Manager-Session-306"),
    (relayed_with_adds(to_worker=True), "Manager-Session-306"),
])
def test_a_ruling_with_the_managers_reading_round_trips_every_parser(message, relay):
    import oc_ask
    import oc_history
    import usage_db_turns
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert (head["sender"], head["dan"], tail["relay"]) == (None, "rules", relay), message
    body = message[head.end():tail.start()]
    assert body.index(TEXT) < body.index(f"{relay} adds (its reading, not Dan's): ") < body.index(ADDS)
    record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": message}}
    assert oc_history.queued_message(record) == oc_claude_view.queued_message(record) == {
        "text": message, "origin": "steer", "source_uuid": None}
    assert oc_claude_view.STEER_HEAD.match(message) and message.startswith(oc_claude_view.STEER_PREFIXES)
    assert usage_db_turns.LABEL_RX.match(message)["dan"] == "rules"
    assert usage_db_turns.RELAY_TAIL.search(message).group(1) == relay
    assert oc_ask.question_of(message) == message
    assert oc_steer.STEER_KINDS[head["dan"]] == "relay"


@pytest.mark.parametrize("text", ['Dan, 14:02: "hold the second wave": it waits.', "*“Hold it until Monday.”*",
                                  "> Hold the second wave.\nIt waits for the audit.", "«Hold it»"])
def test_a_ruling_that_quotes_dan_draws_no_warning(text):
    assert oc_steer.unquoted_rules_warning(text) is None


@pytest.mark.parametrize("text", [TEXT, "So: anything starred stays.", "It's Dan's call.", 'An empty "" pair.'])
def test_a_ruling_that_quotes_nothing_is_warned_about_never_refused(text):
    assert oc_steer.unquoted_rules_warning(text) == oc_steer.UNQUOTED_RULES
    assert "Not refused" in oc_steer.UNQUOTED_RULES and "--adds-file" in oc_steer.UNQUOTED_RULES


@pytest.mark.parametrize("flags", [["--asks"], ["--rules", "--under", "[ap:9YT8P2]"], ["--rules", "--allocator"]])
def test_adds_go_with_rules_alone_and_are_refused_before_anything_is_read(monkeypatch, capsys, flags):
    import sys
    monkeypatch.setattr(sys, "argv", ["oc.sh steer", "[ap:PROG01]", *flags, "--adds-file", "adds.md", "--file",
                                      "steer.md"])
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *_: pytest.fail("must refuse before reading input"))
    monkeypatch.setattr(oc_steer, "identify", lambda: pytest.fail("must refuse before caller lookup"))
    with pytest.raises(SystemExit) as error:
        oc_steer.main()
    assert error.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("REFUSED: --") and "Nothing sent." in out


def test_adds_and_the_ruling_cannot_both_read_stdin(monkeypatch):
    import sys
    monkeypatch.setattr(sys, "argv", ["oc.sh steer", "[ap:PROG01]", "--rules", "--adds-file", "-", "--file", "-"])
    with pytest.raises(SystemExit) as error:
        oc_steer.main()
    assert error.value.code == 2


# ------------------------------------------------------------------------------------ the memory's Desk

DESK_WHO = {**ADHOC, "kind": "desk", "label": "Desk-014", "reply": "oc.sh steer --manager", "manager": False,
            "fork": False, "stamp": None, "program": None, "socket": None}


def desk_message(rules=True, to_worker=False, text=TEXT):
    """One Desk steer as --desk 014 composes it: its own label, and rules only under the Desk's permission."""
    v = oc_steer.voice(DESK_WHO, rules, None, oc_steer.DESK_PERMISSION, to_worker=to_worker)
    return oc_steer.compose(text, rules, None, worker_reminder=to_worker, sender=v["sender"], under=v["under"],
                            reply=v["reply"], reminder=v["reminder"])


def test_a_desk_message_round_trips_every_reader_and_is_never_dans():
    assert oc_steer.DESK_PERMISSION == "[ap:9CZAZP]"
    message = desk_message()
    assert message == (f"Desk-014 rules, under [ap:9CZAZP]: {TEXT} (from Desk-014, not Dan; reply with "
                       "oc.sh steer --manager)")
    head, tail = oc_steer.LABEL_HEAD.match(message), oc_steer.LABEL_TAIL.search(message)
    assert (head["sender"], head["kind"], head["under"], head["dan"]) == ("Desk-014", "rules", "[ap:9CZAZP]", None)
    assert (tail["from"], tail["via"], tail["relay"], tail["reply"]) == ("Desk-014", None, None,
                                                                         "oc.sh steer --manager")
    assert not message.startswith("Dan ") and not oc_steer.dans_words(message)
    assert not oc_steer.manager_sent(message, DESK_WHO)
    record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": message}}
    assert oc_claude_view.queued_message(record)["origin"] == "steer"
    assert oc_claude_view.STEER_HEAD.match(message)
    assert oc_steer.voice(DESK_WHO, True, None, oc_steer.DESK_PERMISSION)["kind"] == (
        "Desk-014 rules, under [ap:9CZAZP] · the memory's Desk: a proxy ruling for Dan, never Dan's")


def test_a_desk_asks_is_the_desks_own_message_too():
    assert desk_message(rules=False) == (f"Desk-014 writes: {TEXT} (from Desk-014, not Dan; reply with oc.sh "
                                         "steer --manager)")
    assert oc_steer.rules_refusal(DESK_WHO, "[ap:PROG01]", under=oc_steer.DESK_PERMISSION) is None


@pytest.mark.parametrize("rules, kind", [(True, "relay"), (False, "steer")])
def test_a_desk_send_stamps_it_as_the_desks_own_script(rules, kind):
    stamp = oc_steer.steer_stamp(desk_message(rules=rules), DESK_WHO, say=False)
    assert (stamp["kind"], stamp["sender"], stamp["sender_kind"]) == (kind, "Desk-014", "script")


def test_a_desk_message_to_a_worker_keeps_the_workers_reminder():
    message = desk_message(to_worker=True)
    assert message == (f"Desk-014 rules, under [ap:9CZAZP]: {TEXT}\n\n{oc_steer.WORKER_REMINDER}\n"
                       "(from Desk-014, not Dan; reply with oc.sh steer --manager)")


def desk_args(argv):
    return oc_steer.build_parser().parse_args([*argv, "--file", "steer.md"])


@pytest.mark.parametrize("argv", [["[ap:PROG01]", "--rules", "--desk", "014"],
                                  ["[ap:PROG01]", "--rules", "--desk", "014", "--under", "[ap:OTHER1]"],
                                  ["--manager", "primary", "--rules", "--desk", "014"]])
def test_desk_rules_without_the_permission_are_refused_before_any_routing(monkeypatch, capsys, argv):
    import asyncio

    async def no_routing(*args, **kwargs):
        pytest.fail("must refuse before manager routing")
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(ADHOC))
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *_: TEXT)
    monkeypatch.setattr(oc_steer, "run_manager", no_routing)
    assert asyncio.run(oc_steer.run(desk_args(argv))) == 1
    out = capsys.readouterr().out
    assert out.startswith("REFUSED:") and "Nothing sent." in out and oc_steer.DESK_PERMISSION in out


def test_desk_asks_reach_manager_routing_with_the_desks_label(monkeypatch):
    import asyncio
    calls = {}

    async def fake_run_manager(args, text, handle, **kwargs):
        calls.update({"args": args, "text": text, "handle": handle})
        return 0
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(ADHOC))
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *_: TEXT)
    monkeypatch.setattr(oc_steer, "run_manager", fake_run_manager)
    assert asyncio.run(oc_steer.run(desk_args(["--manager", "primary", "--asks", "--desk", "014"]))) == 0
    assert (calls["handle"], calls["text"], calls["args"].desk) == ("primary", TEXT, "014")


def test_desk_rules_under_its_permission_pass_the_gate_to_a_program(monkeypatch, capsys):
    import asyncio

    class Reached(Exception):
        pass

    async def resolve(*args, **kwargs):
        raise Reached
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(ADHOC))
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *_: TEXT)
    monkeypatch.setattr(oc_steer, "standing_role", lambda *_: None)
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: {})
    monkeypatch.setattr(oc_steer, "resolve_conductor", resolve)
    args = desk_args(["[ap:PROG01]", "--rules", "--desk", "014", "--under", oc_steer.DESK_PERMISSION])
    with pytest.raises(Reached):
        asyncio.run(oc_steer.run(args))
    assert "REFUSED" not in capsys.readouterr().out
