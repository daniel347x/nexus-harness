"""A history store for the rig, cloned from the live store's record shape, read-only (contract rev 1 §11).

``templates(live_db)`` reads the live store's session records once with a read-only connection (``mode=ro``, closed
at once; never the 35 GB of events, rows and raw bytes, never a write): its finished records and tombstones, as JSON
text, with a census of what it read. ``write(root, n, ...)`` writes ``n`` history records into a scratch store through
the measured host's own ``Store`` (so its schema is that host's), each a template turned into an inert copy:

- **a new identity:** every UUID in the record (its own, its parent's, its runs') replaced by a fresh one;
- **no live path:** the home folder in every string replaced by the scratch root, so no path names a live file;
- **inert:** owner gone, no process witness or PID, the session folder recorded missing, and every field startup or
  a clock pass acts on removed (pending inputs, recoveries, retries, escalations, open turns, usage halts, pending
  forgets), so the host skips it at start exactly as today's host skips a finished record;
- **spread over a year:** every timestamp shifted together so its last activity falls uniformly in the past 365 days
  (a tombstone's archive time moves with it);
- **re-keyed labels:** program (one of 2,000 programs), socket (one per record), title (``rig history N``); its role
  and every other field and byte stay the template's, so a clone weighs what a live record weighs (13.5 KB on
  2026-11-28).

Tombstones and finished records are drawn in the live store's proportion. Run as a script by ``run.py`` with the
measured tree's ``scripts`` folder first on ``sys.path``::

    python -I clone.py write --scripts DIR --root DIR --count N [--seed S] [--live-db PATH]

It prints one JSON line: the census and what it wrote.
"""
import argparse
import json
import math
import os
import random
import re
import sqlite3
import sys
import time
import uuid
from pathlib import Path

LIVE_DB = Path.home() / '.local/state/opencode-companion/claude-headless/host.sqlite3'
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
INERT = ('pending_message_uuids', 'pending_recovery', 'native_retry_active', 'background_unsettled', 'background_tasks',
         'native_wake_pending', 'protocol_attention', 'reconstruction_error', 'infrastructure_error',
         'observation_transition', 'annual_auth_candidate', 'pending_escalations', 'setting_control_pending',
         'forget_pending', 'quota_halt', 'pid', 'process_witness', 'silence_onset', 'collection_in_progress')
SECONDS, MILLISECONDS = (1.5e9, 2.1e9), (1.5e12, 2.1e12)  # the epoch ranges a timestamp field can hold
PROGRAMS = 2000


def templates(live_db=LIVE_DB):
    """The live store's finished records and tombstones (JSON text), read once, read-only, and their census."""
    started = time.monotonic()
    db = sqlite3.connect(f'file:{live_db}?mode=ro', uri=True, timeout=5)
    try:
        rows = db.execute('SELECT record FROM sessions').fetchall()
    finally:
        db.close()
    finished, tombstones, live, undecodable = [], [], 0, 0
    for (text,) in rows:
        try:
            record = json.loads(text)
        except ValueError:
            undecodable += 1
            continue
        if record.get('archived'):
            tombstones.append(text)
        elif record.get('owner') == 'gone' and record.get('state') in ('exited', 'launch_failed'):
            finished.append(text)
        else:
            live += 1
    census = {'records': len(rows), 'tombstones': len(tombstones), 'finished': len(finished), 'live_skipped': live,
              'undecodable': undecodable, 'read_s': round(time.monotonic() - started, 3),
              'mean_bytes': {'tombstone': round(sum(map(len, tombstones)) / max(1, len(tombstones))),
                             'finished': round(sum(map(len, finished)) / max(1, len(finished)))}}
    return finished, tombstones, census


def _recency(record):
    stamps = [record.get(key) for key in ('last_activity_at', 'last_input_at', 'context_generation_started_at',
                                          'first_launched_at')]
    stamps = [value for value in stamps if type(value) in (int, float) and math.isfinite(value)]
    return max(stamps) if stamps else None


def _shift(value, seconds):
    """Every timestamp in a JSON value moved by ``seconds`` (epoch seconds and epoch milliseconds alike)."""
    if isinstance(value, dict):
        return {key: _shift(item, seconds) for key, item in value.items()}
    if isinstance(value, list):
        return [_shift(item, seconds) for item in value]
    if type(value) in (int, float) and math.isfinite(value):
        if SECONDS[0] <= value <= SECONDS[1]:
            return type(value)(value + seconds) if type(value) is float else int(value + seconds)
        if MILLISECONDS[0] <= value <= MILLISECONDS[1]:
            return type(value)(value + seconds * 1000) if type(value) is float else int(value + seconds * 1000)
    return value


# @beacon[
#   id=opc@rig.inert_clone,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One live-store template turned into an inert history record for the rig: every UUID fresh, the home folder replaced by the scratch root, owner gone with no witness or PID and its folder recorded missing, every field startup or a clock pass acts on removed, timestamps shifted together into the past year, program socket and title re-keyed; role and bytes stay the template's.,
# ]
def inert_clone(text, index, now, rng, scratch_root, home=str(Path.home())):
    """One template turned into an inert history record (see the module docstring)."""
    fresh = {}
    text = UUID.sub(lambda found: fresh.setdefault(found.group(0), str(uuid.UUID(int=rng.getrandbits(128), version=4))),
                    text)
    record = json.loads(text.replace(home, scratch_root))
    for key in INERT:
        record.pop(key, None)
    record['primary_turn_open'] = False
    record['owner'] = 'gone'
    if record.get('state') not in ('exited', 'launch_failed'):
        record['state'] = 'exited'
    record['session_directory_missing'] = True
    anchor = _recency(record)
    if anchor is not None:
        record = _shift(record, (now - rng.uniform(0, 365 * 86400)) - anchor)
    sid = record.get('native_uuid') or str(uuid.UUID(int=rng.getrandbits(128), version=4))
    record['native_uuid'], record['execution_id'] = sid, 'cc-' + sid
    core = f'H{index % PROGRAMS:05d}'
    record['program'] = f'[ap:{core}]'
    record['socket'] = f'[ap:R{index:05d}]' if index < 100000 else f'[ap:R{index % 100000:05d}]'
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    labels.update(title=f'rig history {index}', **({'program_core': core} if 'program_core' in labels else {}))
    record['labels'] = labels
    return sid, record


def write(root, count, scripts, *, seed=1, live_db=LIVE_DB, batch=5000):
    """``count`` inert clones into the store at ``root`` through the measured tree's own Store."""
    sys.path.insert(0, str(scripts))
    from claude_headless.store import Store
    finished, tombstones, census = templates(live_db)
    if not finished and not tombstones:
        raise SystemExit('no finished record or tombstone to clone from')
    rng, now = random.Random(seed), time.time()
    share = len(tombstones) / (len(tombstones) + len(finished))
    started, written, kinds = time.monotonic(), 0, {'tombstone': 0, 'finished': 0}
    store = Store(Path(root))
    try:
        while written < count:
            with store.batch():
                for _ in range(min(batch, count - written)):
                    tombstone = bool(tombstones) and (not finished or rng.random() < share)
                    text = rng.choice(tombstones if tombstone else finished)
                    sid, record = inert_clone(text, written, now, rng, str(Path(root).resolve()))
                    kinds['tombstone' if tombstone else 'finished'] += 1
                    store.put('sessions', sid, record)
                    written += 1
        mean = store.db.execute('SELECT AVG(length(record)) FROM sessions').fetchone()[0]
    finally:
        store.db.close()
    return {'census': census, 'written': written, 'kinds': kinds, 'mean_bytes': round(mean or 0),
            'write_s': round(time.monotonic() - started, 3), 'root': str(root)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    writer = commands.add_parser('write')
    writer.add_argument('--scripts', required=True)
    writer.add_argument('--root', required=True)
    writer.add_argument('--count', type=int, required=True)
    writer.add_argument('--seed', type=int, default=1)
    writer.add_argument('--live-db', default=str(LIVE_DB))
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    live_root = LIVE_DB.parent.resolve()
    if root == live_root or live_root in root.parents:
        raise SystemExit('refused: the clone is written to a scratch root, never the live one')
    os.umask(0o077)
    root.mkdir(parents=True, exist_ok=True)
    print(json.dumps(write(root, args.count, args.scripts, seed=args.seed, live_db=Path(args.live_db))), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
