"""Pane projections of the shared card/pin owners; no card text writes or polling."""
import asyncio
import threading
import time

from program_cards import GROUPS, core_of, group

PAUSE_FIELDS = ('since', 'by', 'via', 'why', 'underlying')   # the cards answer's pauses block (U03 2UPBBM §6.8)


def snapshot(cards, pins, evidence, core=None, *, pauses=None):
    """Join active stars in timestamp/key order with local cards/evidence, never Workflowy; each program carries
    its Reports part and seal facts (sealed, seal_outcome, sealed_at), grouping by Program Core's lifecycle and its
    pause: ``pauses`` is {core: Program Core's pause} for the programs it reads paused (program_cards.pauses, the
    caller's one read; None: none known), passed to the card rule as ``pause``. The answer carries them beside the
    caller's ``seals`` as ``pauses``: {core: {since, by, via, why, underlying}} for each pause in force, what the rows,
    the Running strip and the phone read (its marker and ⋯); none decides a pause itself."""
    from engine.meta import rules
    stored = cards.all()
    stars = pins.all()
    rows = [row for side in evidence.snapshot() for row in side if type(row.get('live')) is bool]
    ledger = evidence.ledger()
    shown = {identity: {key: pause.get(key) for key in PAUSE_FIELDS}
             for identity, pause in (pauses or {}).items() if isinstance(pause, dict) and pause.get('in_force')}

    def project(identity):
        card = stored.get(identity) or {}
        entry = stars.get('program:' + identity)
        members = [row for row in rows if row.get('program') == identity]
        live = any(row['live'] for row in members) if members else None
        clocks = [row['last_at'] / 1000 for row in members if row.get('last_at')]
        quiet_since = max(clocks) if clocks and live is False else None
        seal = ledger.get(identity)
        # Program Core's lifecycle (R8): the seal's outcome (completed | stopped | None) and the card's typed seal request
        life = rules.lifecycle(seal, request=card.get('seal_request'))
        outcome = life['sealed']
        mark = (entry or {}).get('mark')
        key, reason = group(card or None, live=live, quiet_since=quiet_since, sealed=life, mark=mark,
                            pause=(pauses or {}).get(identity))
        return {'core': identity, 'title': card.get('title') or identity,
                'kind': card.get('kind'), 'group': key, 'reason': reason, 'live': live,
                'sealed': outcome is not None, 'seal_outcome': outcome,
                'sealed_at': (seal or {}).get('sealed_at') if outcome else None,
                'mark': mark, 'starred': entry is not None,
                **{part: card.get(part) for part in ('purpose', 'progress', 'result', 'reports', 'owed', 'card')},
                'root': card.get('root') or f'[ap:{identity}]',
                'from_workflowy_at': card.get('workflowy_modified')}

    answer = {'schemaVersion': 1, 'as_of': time.time(), 'card_cores': list(stored), 'pauses': shown}
    if core is not None:
        return {**answer, 'program': project(core_of(core))}
    grouped = {key: [] for key in GROUPS}
    # Restar and Undo preserve chronology; key breaks ties independently of reinsertion.
    for key in sorted(stars, key=lambda key: (stars[key]['pinned_at'], key)):
        if key.startswith('program:'):
            program = project(key[len('program:'):])
            grouped[program['group']].append(program)
    # Already loaded above: unstarred and History rows need the same report icons, without a second read.
    return {**answer, 'groups': [{'key': key, 'programs': grouped[key]} for key in GROUPS],
            'reports': {identity: card['reports']['items'] for identity, card in stored.items() if card.get('reports')}}


def progress(cards, cores):
    """Read the listed programs' progress and report items together from the stat-keyed local store."""
    lines, reports = {}, {}
    for core in cores:
        card = cards.load(core)
        if card and card.get('progress'):
            lines[core] = card['progress']
        if card and card.get('reports'):
            reports[core] = card['reports']['items']
    return {'schemaVersion': 1, 'as_of': time.time(), 'progress': lines, 'reports': reports}


class FreshWorkflowy:
    """Thin async adapter for A's sync; a late transport read cannot heal a file.

    The request's two-second deadline covers initialization, transport and waiting
    for A's program lock. A synchronous MCP read runs in a daemon thread so an
    unresponsive observer cannot make asyncio.run wait for executor shutdown.
    Cancellation leaves that thread read-only; only the awaiting sync can save.
    """
    def __init__(self, factory, deadline):
        self.factory, self.deadline = factory, deadline

    async def call(self, family, verb, params):
        ready, result = threading.Event(), []

        def read():
            try:
                client = self.factory()
                client.timeout = max(.001, self.deadline - time.monotonic())
                result.append((True, client.call(family, verb, params)))
            except Exception as error:
                result.append((False, error))
            finally:
                ready.set()

        threading.Thread(target=read, daemon=True).start()
        while not ready.is_set():
            await asyncio.sleep(.01)
        success, value = result[0]
        if not success:
            raise value
        return value


def fresh(cards, core, factory, seconds=2):
    """Fail soft, using A's locked heal and never a second parser or save path."""
    async def read():
        try:
            await asyncio.wait_for(cards.sync(FreshWorkflowy(factory, time.monotonic() + seconds),
                                             f'[ap:{core}]', source='fresh'), timeout=seconds)
            return 'checked'
        except Exception:
            return 'unavailable'

    return asyncio.run(read())
