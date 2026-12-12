"""The seal index, kept in the engine store's ``prog_records`` (``kind='seal'``, ``id='current'``).

One row per program holds its latest seal (``state`` sealed or reopened) and the append-only ``history`` of every
transition, so a reopen keeps the original ``sealed_at`` and ``oc.sh posture --at`` can replay the ledger. The public
API is unchanged: ``append`` writes one transition, ``latest`` keeps reopened programs, ``read`` is what every reader
means by "sealed", ``get`` is the one-program primary-key lookup and ``outcome`` is the one outcome rule.

Every reader fails closed while ``prog_meta['records_migrated_at']`` is unset (``ProgNotMigrated``, never ``{}`` or
``None``) and an unreadable store raises, so the restart-before-import window is never read as "nothing sealed".
"""
from __future__ import annotations

import re
import time

from engine.prog import ProgRecords
from engine.store import Store


def _program(core) -> str:
    """The bracketed canonical program handle for a core or an already bracketed one."""
    value = core if isinstance(core, str) else str(core)
    return value if value.startswith("[ap:") else f"[ap:{value}]"


# @beacon[
#   id=opc-history@oc_seal_ledger.append,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=Append one seal transition to the engine store's prog_records (a seal, or a reopen that keeps the original sealed_at) through ProgRecords.record_seal_entry, preserving the append-only history; the caller's Store is used when given, else one Store.open. A bad outcome/state is a ValueError and an unmigrated store fails closed with ProgNotMigrated.,
# ]
def append(core, sealed_at, seal, by, *, via=None, outcome=None, state=None, store=None):
    """Append a seal (or, with state='reopened', an Unseal) in epoch milliseconds."""
    if outcome not in (None, 'completed', 'stopped') or state not in (None, 'reopened'):
        raise ValueError(f'seal index: bad outcome {outcome!r} or state {state!r}')
    moment = int(time.time() * 1000)
    program = _program(core)

    def record(owner):
        return owner.record_seal_entry(program, sealed_at_ms=int(sealed_at), seal_ap=seal, by=by,
                                       via=via, outcome=outcome, state=state, at_ms=moment)

    if store is not None:
        return record(ProgRecords(store, clock=time.time))
    with Store.open() as opened:
        ProgRecords.ensure(opened)
        return record(ProgRecords(opened, clock=time.time))


def _entry(value):
    """A well-formed ledger record, keeping any extra fields without a migration."""
    return (isinstance(value, dict) and isinstance(value.get('core'), str)
            and re.fullmatch(r'[A-Z0-9]{6}', value['core'])
            and type(value.get('sealed_at')) in (int, float)
            and type(value.get('at')) in (int, float)
            and value.get('by') in ('oc_seal', 'backfill')
            and value.get('outcome', 'completed') in ('completed', 'stopped')
            and value.get('state', 'sealed') in ('sealed', 'reopened')
            and (value.get('seal') is None or (isinstance(value.get('seal'), str)
                 and re.fullmatch(r'\[ap:[A-Z0-9]{6}\]', value['seal']))))


# @beacon[
#   id=opc-history@oc_seal_ledger.read,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sealed set every reader uses: each program's current seal record with reopened programs dropped, in ONE SQLite query; an unmigrated or unreadable store raises (ProgNotMigrated / StoreError / OSError) and is never an empty set.,
# ]
def read(*, store=None) -> dict[str, dict]:
    """Programs sealed now: every current seal record whose latest state is not a reopen."""
    if store is not None:
        return ProgRecords.seals_active(store)
    with Store.reader() as reader:
        return ProgRecords.seals_active(reader)


def outcome(entry) -> str | None:
    """The one seal-outcome rule for Cards and oc_starred: None unsealed; a record without `outcome` is completed."""
    if not entry or entry.get('state') == 'reopened':
        return None
    return 'stopped' if entry.get('outcome') == 'stopped' else 'completed'


# @beacon[
#   id=opc-history@oc_seal_ledger.latest,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=Latest seal records keyed by core in one query, optionally scoped by handles and sharing the caller's Store and WAL snapshot; reopened records and history stay intact, and an unreadable or unmigrated store raises.,
# ]
def latest(handles=None, *, store=None) -> dict[str, dict]:
    """Read current seals for the requested programs on the supplied snapshot; reopen records are kept."""
    if store is not None:
        return ProgRecords.seals_latest(store, handles=handles)
    with Store.reader() as reader:
        return ProgRecords.seals_latest(reader, handles=handles)



# @beacon[
#   id=opc-history@oc_seal_ledger.get,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=One program's current seal record by O(1) primary-key lookup in ONE SQLite query (a reopen kept, the original sealed_at preserved); the single-program read, never the whole ledger. An unmigrated or unreadable store raises.,
# ]
def get(core: str, *, store=None) -> dict | None:
    """The program's current seal record, core or ``[ap:CORE]``; None when it has none."""
    program = _program(core)
    if store is not None:
        return ProgRecords.seal_get(store, program)
    with Store.reader() as reader:
        return ProgRecords.seal_get(reader, program)
