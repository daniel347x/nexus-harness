"""The label grammar every steer carries (oc_steer.compose · voice · compose_manager), offline: each sender row composed,
then parsed back through the one App regex (LABEL_HEAD at the start, LABEL_TAIL at the end) and through History's
reader (oc_history.queued_origin), so the Manager App, History and the senders can never drift apart."""
import pytest

import oc_history
import oc_managers
import oc_steer

TEXT = "Hold the second wave until the audit lands."
CID = "cc-1234abcd-0000-4000-8000-000000000001"


def who(record, backend="claude"):
    return oc_managers.identity_of({"conversation": CID, "backend": backend, "manager": False, "numbers": []}, record)


CONDUCTOR = who({"role": "conductor", "program": "[ap:PROG01]", "labels": {"registry_n": 20}})
WORKER = who({"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]"})
LEAD = who({"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK02]", "labels": {"seat_role": "lead"}})
HELPER = who({"role": "helper", "socket": "[ap:HELP01]", "parent": "cc-lead0001"})
FORK = who({"role": "worker", "labels": {"kind": "fork", "manager_session": "261"}})
MANAGER = {"conversation": "cc-mgr", "backend": "claude", "manager": True, "numbers": ["261"], "kind": "manager"}
UNKNOWN = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


def program_message(sender, rules, nnn="261", under=None, to_worker=False, text=TEXT):
    v = oc_steer.voice(sender, rules, nnn, under, to_worker=to_worker)
    return oc_steer.compose(text, rules, nnn, worker_reminder=to_worker, sender=v["sender"], under=v["under"],
                            reply=v["reply"], reminder=v["reminder"])


ROWS = [  # (message, sender, kind, under, dan, reply)
    (program_message(MANAGER, True), None, None, None, "rules", None),
    (program_message(MANAGER, False), "Manager-Session-261", "asks", None, None, "oc.sh steer --manager 261"),
    (program_message(MANAGER, False, to_worker=True), "Manager-Session-261", "asks", None, None, None),
    (program_message(MANAGER, True, nnn="261-a", under="[ap:9YT8P2]"), "Manager-Session-261-a", "rules",
     "[ap:9YT8P2]", None, "oc.sh steer --manager 261-a"),
    (program_message(UNKNOWN, False), None, None, None, "asks", None),
    (program_message(FORK, True), None, None, None, "rules", None),
    (program_message(FORK, False), "session cc-1234abcd", "asks", None, None, None),
    (program_message(CONDUCTOR, False), "Conductor -020 of [ap:PROG01]", "asks", None, None,
     'oc.sh steer "[ap:PROG01]"'),
    (program_message(CONDUCTOR, True, to_worker=True), "Conductor -020 of [ap:PROG01]", "rules", None, None,
     'oc.sh steer "[ap:PROG01]"'),
    (program_message(WORKER, False), "worker on [ap:SOCK01]", "asks", None, None,
     'oc.sh steer "[ap:PROG01]" --sid cc-1234abcd'),
    (program_message(LEAD, True, to_worker=True), "lead seat on [ap:SOCK02]", "rules", None, None,
     'oc.sh steer "[ap:PROG01]" --sid cc-1234abcd'),
    (program_message(HELPER, False), "helper on [ap:HELP01]", "asks", None, None,
     'oc.sh steer "[ap:HELP01]" --sid cc-1234abcd'),
    (oc_steer.compose_manager(TEXT, False, "260-a"), "Manager-Session-260-a", "asks", None, None,
     "oc.sh steer --manager 260-a"),
    (oc_steer.compose_manager(TEXT, True, "260"), None, None, None, "rules", "oc.sh steer --manager 260"),
    (oc_steer.compose_manager(TEXT, True, "260-a", under="[ap:9YT8P2]"), "Manager-Session-260-a", "rules",
     "[ap:9YT8P2]", None, "oc.sh steer --manager 260-a"),
    (oc_steer.compose_manager(TEXT, False, None, label=CONDUCTOR["label"], reply=CONDUCTOR["reply"]),
     "Conductor -020 of [ap:PROG01]", "asks", None, None, 'oc.sh steer "[ap:PROG01]"'),
    (oc_steer.compose_manager("line one\nline two", False, None, label=FORK["label"]), "session cc-1234abcd", "asks",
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
    assert oc_history.queued_origin({}, message) == "steer"                    # History reads every head as a steer


def test_the_exact_strings():
    assert program_message(MANAGER, True) == f"Dan rules: {TEXT} (relayed by Manager-Session-261)"
    assert program_message(CONDUCTOR, False) == (f"Conductor -020 of [ap:PROG01] asks: {TEXT} (from Conductor -020 of "
                                                 '[ap:PROG01], not Dan; reply with oc.sh steer "[ap:PROG01]")')
    assert program_message(MANAGER, True, nnn="261-a", under="[ap:9YT8P2]") == (
        f"Manager-Session-261-a rules, under [ap:9YT8P2]: {TEXT} (from Manager-Session-261-a, not Dan; reply with "
        "oc.sh steer --manager 261-a)")
    assert program_message(CONDUCTOR, True, to_worker=True) == (
        f"Conductor -020 of [ap:PROG01] rules: {TEXT}\n\n{oc_steer.OWNER_REMINDER}\n(from Conductor -020 of "
        '[ap:PROG01], not Dan; reply with oc.sh steer "[ap:PROG01]")')
    assert program_message(MANAGER, False, to_worker=True) == (
        f"Manager-Session-261 asks: {TEXT}\n\n{oc_steer.WORKER_REMINDER}\n(from Manager-Session-261, not Dan)")
    assert program_message(UNKNOWN, False) == f"Dan asks: {TEXT} (relayed by Manager-Session-261)"   # as before


def test_history_still_reads_dan_s_own_messages_as_his():
    for text in ("slow down, please", "Dan said: carry on", "Conductor said hi", "worker on it: asks: x"):
        assert oc_history.queued_origin({}, text) == "queued"


def test_who_may_rule_whom():
    refuse = oc_steer.rules_refusal
    assert refuse(MANAGER, "[ap:OTHER1]") is None and refuse(UNKNOWN, "[ap:OTHER1]") is None
    assert refuse(FORK, "[ap:OTHER1]") is None                                  # relays Dan's ruling, as before
    assert refuse(CONDUCTOR, "[ap:PROG01]") is None
    assert "its own program's sessions" in refuse(CONDUCTOR, "[ap:OTHER1]")
    assert "its own program's sessions" in refuse(CONDUCTOR, "[ap:PROG01]", target_program="[ap:OTHER1]")
    assert refuse(WORKER, "[ap:PROG01]", target_parent=CID) is None             # its own helper
    assert "rules no one but its own helper" in refuse(WORKER, "[ap:PROG01]", target_parent="cc-someone")
    assert 'ask "[ap:PROG01]" --max 540' in refuse(LEAD, "[ap:PROG01]")
    assert "a helper rules no one" in refuse(HELPER, "[ap:PROG01]")
