"""The scale rig through the companion's test launcher, only when asked: ``CLAUDE_RIG=w1`` (contract rev 1 §11).

    CLAUDE_RIG=w1 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py

Runs in the background (W1 is ten minutes of streaming plus setup). The ordinary suite skips it. Optional overrides:
``CLAUDE_RIG_STREAMING``, ``CLAUDE_RIG_IDLE``, ``CLAUDE_RIG_SECONDS``.
"""
import os
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get('CLAUDE_RIG') != 'w1', reason='the rig runs only when CLAUDE_RIG=w1')


def test_w1_write_capacity():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run
    out = os.environ.get('CLAUDE_RIG_OUT') or str(Path(os.environ.get('TMPDIR', '/tmp')) / 'rig-out')
    argv = ['w1', '--out', out, '--streaming', os.environ.get('CLAUDE_RIG_STREAMING', '150'),
            '--idle', os.environ.get('CLAUDE_RIG_IDLE', '10'), '--seconds', os.environ.get('CLAUDE_RIG_SECONDS', '600')]
    assert run.main(argv) == 0  # the budgets are reported in w1.md / w1.json, never asserted here
