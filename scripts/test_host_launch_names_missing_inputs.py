"""Host.launch names a missing cwd/model/effort/system_prompt instead of a TypeError the envelope hides,
and failure_envelope logs the traceback of any error it hides behind operation_failed."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from claude_headless import errors
from claude_headless.host import Host, SendBusy


def test_launch_without_cwd_or_prompt_is_a_named_refusal():
    fake_self = SimpleNamespace(stopping=False)
    with pytest.raises(SendBusy) as exc:
        asyncio.run(Host.launch(fake_self, model="claude-opus-5-5", effort="xhigh"))
    assert exc.value.code == "invalid_argument"
    assert "cwd" in str(exc.value) and "system_prompt" in str(exc.value)
    reply = errors.failure_envelope(exc.value)
    assert reply["code"] == "invalid_argument" and "cwd" in reply["message"]


def test_hidden_errors_are_logged_with_traceback(caplog):
    try:
        raise TypeError("launch() missing 2 required keyword-only arguments")
    except TypeError as error:
        with caplog.at_level(logging.ERROR, logger=errors.__name__):
            reply = errors.failure_envelope(error)
    assert reply["code"] == errors.OPERATION_FAILED
    assert "missing 2 required" not in reply["message"]
    record = caplog.records[-1]
    assert "missing 2 required" in record.getMessage() and record.exc_info is not None
