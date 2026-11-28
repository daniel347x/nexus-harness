"""The scale rig through the companion's test launcher, only when asked (contract rev 1 §11). In the background:

    CLAUDE_RIG=w1 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py
    CLAUDE_RIG=full CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py

W1 is ten minutes of streaming plus setup; the full rig about twenty-five minutes (a 100,000-record clone, 500
stand-ins, the quiet probes, a five-minute storm, a warm restart). The ordinary suite skips both. Overrides:
``CLAUDE_RIG_STREAMING``, ``CLAUDE_RIG_IDLE``, ``CLAUDE_RIG_SECONDS`` (W1 600, full 300); for ``full`` also
``CLAUDE_RIG_RECORDS``, ``CLAUDE_RIG_SMALL``, ``CLAUDE_RIG_LIVE``, ``CLAUDE_RIG_CALLERS``. Which host:
``CLAUDE_RIG_HOST_REF`` (the git ref whose host is measured, default ``HEAD``: e.g. ``origin/host-architecture-r1``
after a ``git fetch``), ``CLAUDE_RIG_HOST_SCRIPTS`` (a checkout's ``scripts`` folder as it is on disk, instead of a
ref), ``CLAUDE_RIG_READER`` (``on``/``off``: line B's Reader switch for the scratch host) and ``CLAUDE_RIG_ROWS``
(``inline``/``file``: R1's rows mode for it), ``CLAUDE_RIG_SYNC`` (``inline``/``group``: R2's sync mode, which
sets ``CLAUDE_HOST_SYNC`` for the rig's host). ``CLAUDE_RIG_SPLIT=1`` times every core step and commit in wall and CPU
time (the commit/sync split in ``split``). ``CLAUDE_RIG=b10`` is B10 on the full rig with the Reader on (about twenty
minutes); its phases take ``CLAUDE_RIG_HOLD`` (30), ``CLAUDE_RIG_FREEZE`` (60), ``CLAUDE_RIG_FLOOD`` (600),
``CLAUDE_RIG_SLOW`` (16) and ``CLAUDE_RIG_ABANDONED`` (64). ``CLAUDE_RIG=reader`` profiles the Reader on the same rig
(clarification 122: the whole load for ``CLAUDE_RIG_SECONDS``, 240, then the callers alone for twice the hold, then the
same calls at 1, 8 and 50 callers and the App's live poll from 8 tabs against one, ``CLAUDE_RIG_SWEEP_SECONDS`` 30
each; about fifteen minutes).
"""
import os
import sys
from pathlib import Path

import pytest

MODE = os.environ.get('CLAUDE_RIG')
pytestmark = pytest.mark.skipif(MODE not in ('w1', 'full', 'crash', 'powercut', 'b10', 'reader'),
                                reason='the rig runs only when CLAUDE_RIG names a mode')


def options():
    out = os.environ.get('CLAUDE_RIG_OUT') or str(Path(os.environ.get('TMPDIR', '/tmp')) / 'rig-out')
    argv = ['--out', out, '--streaming', os.environ.get('CLAUDE_RIG_STREAMING', '150'),
            '--idle', os.environ.get('CLAUDE_RIG_IDLE', '10'),
            '--seconds', os.environ.get('CLAUDE_RIG_SECONDS', {'w1': '600', 'full': '300', 'reader': '240'}.get(MODE, '60'))]
    for env, flag in (('CLAUDE_RIG_HOST_REF', '--host-ref'), ('CLAUDE_RIG_HOST_SCRIPTS', '--host-scripts'),
                      ('CLAUDE_RIG_READER', '--reader'), ('CLAUDE_RIG_RECORDS', '--records'),
                      ('CLAUDE_RIG_SMALL', '--small'), ('CLAUDE_RIG_LIVE', '--live'),
                      ('CLAUDE_RIG_CALLERS', '--callers'), ('CLAUDE_RIG_ROWS', '--rows'),
                      ('CLAUDE_RIG_SYNC', '--sync'), ('CLAUDE_RIG_KILL_AFTER', '--kill-after'),
                      ('CLAUDE_RIG_SENDERS', '--senders'),
                      ('CLAUDE_RIG_HOLD', '--hold'), ('CLAUDE_RIG_FREEZE', '--freeze'), ('CLAUDE_RIG_FLOOD', '--flood'),
                      ('CLAUDE_RIG_SLOW', '--slow'), ('CLAUDE_RIG_ABANDONED', '--abandoned'),
                      ('CLAUDE_RIG_SWEEP_SECONDS', '--sweep-seconds')):
        if os.environ.get(env):
            argv += [flag, os.environ[env]]
    if os.environ.get('CLAUDE_RIG_SPLIT'):
        argv.append('--split')
    return argv


def test_rig():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run
    assert run.main([MODE, *options()]) == 0  # the budgets are reported in <mode>.md / <mode>.json, never asserted
