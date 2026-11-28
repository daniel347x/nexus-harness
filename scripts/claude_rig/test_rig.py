"""The scale rig through the companion's test launcher, only when asked (contract rev 1 §11). In the background:

    CLAUDE_RIG=w1 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py

W1 is ten minutes of streaming plus setup. The ordinary suite skips it. Optional overrides: ``CLAUDE_RIG_STREAMING``,
``CLAUDE_RIG_IDLE``, ``CLAUDE_RIG_SECONDS``; ``CLAUDE_RIG_HOST_REF`` (the git ref whose host is measured, default
``HEAD``: e.g. ``origin/host-architecture-r1`` after a ``git fetch``), ``CLAUDE_RIG_HOST_SCRIPTS`` (a checkout's
``scripts`` folder as it is on disk, instead of a ref) and ``CLAUDE_RIG_READER`` (``on``/``off``: line B's Reader
switch for the scratch host).
"""
import os
import sys
from pathlib import Path

import pytest

MODE = os.environ.get('CLAUDE_RIG')
pytestmark = pytest.mark.skipif(MODE not in ('w1',), reason='the rig runs only when CLAUDE_RIG names a mode')


def common():
    out = os.environ.get('CLAUDE_RIG_OUT') or str(Path(os.environ.get('TMPDIR', '/tmp')) / 'rig-out')
    argv = ['--out', out]
    for env, flag in (('CLAUDE_RIG_HOST_REF', '--host-ref'), ('CLAUDE_RIG_HOST_SCRIPTS', '--host-scripts'),
                      ('CLAUDE_RIG_READER', '--reader')):
        if os.environ.get(env):
            argv += [flag, os.environ[env]]
    return argv


def test_rig():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run
    argv = [MODE, *common()]
    if MODE == 'w1':
        argv += ['--streaming', os.environ.get('CLAUDE_RIG_STREAMING', '150'),
                 '--idle', os.environ.get('CLAUDE_RIG_IDLE', '10'), '--seconds', os.environ.get('CLAUDE_RIG_SECONDS', '600')]
    assert run.main(argv) == 0  # the budgets are reported in <mode>.md / <mode>.json, never asserted here
