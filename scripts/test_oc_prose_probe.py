"""Offline fixtures for the wire proof; no server or provider is contacted."""

import pytest

from oc_prose_probe import PROMPT, ProbeError, check_body

RULE = "Write each word with ordinary spaces."
REMINDER = "Check word boundaries before writing."


def message(role, text):
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


@pytest.fixture
def developer_body():
    return {"input": [message("developer", "System preamble.\n" + RULE),
                      message("user", REMINDER), message("user", PROMPT)],
            "text": {"verbosity": "medium"}}


def test_rule_in_developer_message(developer_body):
    assert check_body(developer_body, RULE, REMINDER) == "a developer message"


def test_rule_in_system_message(developer_body):
    developer_body["input"][0]["role"] = "system"
    assert check_body(developer_body, RULE, REMINDER) == "a system message"


def test_rule_in_top_level_instructions():
    body = {"instructions": "System preamble.\n" + RULE,
            "input": [{"role": "user", "content": REMINDER}, message("user", PROMPT)],
            "text": {"verbosity": "medium"}}
    assert check_body(body, RULE, REMINDER) == "top-level instructions"


def test_missing_full_rule(developer_body):
    developer_body["input"][0] = message("developer", RULE[:-1])
    with pytest.raises(ProbeError, match="full writing rule was missing"):
        check_body(developer_body, RULE, REMINDER)


def test_missing_reminder(developer_body):
    del developer_body["input"][1]
    with pytest.raises(ProbeError, match="exact reminder was missing"):
        check_body(developer_body, RULE, REMINDER)


def test_reminder_folded_into_prompt_does_not_pass(developer_body):
    developer_body["input"][1:] = [message("user", PROMPT)]
    developer_body["input"][1]["content"].insert(0, {"type": "input_text", "text": REMINDER})
    with pytest.raises(ProbeError, match="separate user message"):
        check_body(developer_body, RULE, REMINDER)


def test_opencode_default_low_verbosity_does_not_pass(developer_body):
    """OpenCode's own verbosity plugin sends "low" when readable-prose's medium did not reach the request."""
    developer_body["text"] = {"verbosity": "low"}
    with pytest.raises(ProbeError, match="text.verbosity was 'low', not readable-prose's 'medium'"):
        check_body(developer_body, RULE, REMINDER)


def test_missing_verbosity_does_not_pass(developer_body):
    del developer_body["text"]
    with pytest.raises(ProbeError, match="text.verbosity was None"):
        check_body(developer_body, RULE, REMINDER)
