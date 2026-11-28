"""Line E · the start by index across a restage ([ap:BQKQDF] 99(4)(b), 114(1)).

A restage for a line A body or derivation bump keeps the start by index: line E's stamp in catalog_meta
(``host.START_SETTLED_STAMP``: the derivation the cards were completed under and ``rules.START_SETTLED_VERSION``) says
the cards' ``settled`` was judged by today's ``rules.start_settled``. A change to ``start_settled`` itself still makes
the start walk every record, until the restage completes and the cards are stamped again. Nothing vouches for a forced
restage, another host's unfinished one, or records rewritten in place (``Cards.start_basis`` answers None). The
version is pinned to the rule's code, so a change to the rule without a bump fails here.
"""
import ast
import asyncio
import hashlib
import inspect
import json
import sqlite3
import textwrap

import claude_headless.catalog.cards as cards
import claude_headless.catalog.rules as rules
import claude_headless.catalog.schema as schema
import claude_headless.host as host_module
from test_claude_cost_passes import build, close, host_on

RULE_DIGESTS = {1: 'b6bf72c43dcee098'}
"""rules.START_SETTLED_VERSION -> the digest of the code its answer comes from (test_the_version_names_its_rule)."""


def stamp(host):
    return schema.meta_get(host.store.db, host_module.START_SETTLED_STAMP)


def today():
    return json.dumps([cards.DERIVATION, rules.START_SETTLED_VERSION])


def read_at_start(host):
    """(walk, records the walk read): an index walk reads the unsettled cards and what the Catalog doubts only."""
    startup = host.startup
    return startup['walk'], startup['reconstructed'] + startup['finished_skipped']


def settle(host):
    """Every owed card step now, then one lifecycle tick: the Catalog serves, and the cards are stamped."""
    host.catalog.run_pending(budget=60)
    asyncio.run(host.lifecycle_tick())


def restaging(host):
    return any(work['kind'] == 'restage' for work in host.catalog.work)


def test_a_body_or_derivation_bump_walks_by_index_and_a_start_settled_change_walks_whole(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    build(root, 300)  # line F's fixture: 100 finished records and 200 tombstones, every folder marked missing
    host = host_on(root)
    assert read_at_start(host) == ('whole', 100) and stamp(host) is None  # a first build: no card to trust
    settle(host)
    assert stamp(host) == today() and host.settled_stamped  # stamped once the cards are complete
    close(host)

    written = []
    plain = schema.meta_set
    monkeypatch.setattr(schema, 'meta_set', lambda db, key, value: (
        written.append(key) if key == host_module.START_SETTLED_STAMP else None, plain(db, key, value))[1])
    host = host_on(root)  # nothing owed: by index, and the stamp, already today's, is not written again
    assert read_at_start(host) == ('index', 0) and written == [] and host.settled_stamped
    close(host)

    # A line A body or derivation bump (no start_settled change): every card restages in the background while the
    # start walks by index on the cards' settled, which the stamp vouches for.
    before = cards.DERIVATION
    monkeypatch.setattr(cards, 'DERIVATION', before + '.body')
    host = host_on(root)
    assert restaging(host) and host.catalog.start_basis() == (before, [])
    assert read_at_start(host) == ('index', 0)
    assert stamp(host) == json.dumps([before, rules.START_SETTLED_VERSION]) and not host.settled_stamped
    settle(host)  # the restage done: the cards are stamped under the new derivation
    assert not restaging(host) and stamp(host) == today() == json.dumps([before + '.body', rules.START_SETTLED_VERSION])
    close(host)

    # start_settled itself changed (with RULES_VERSION, so a restage too): every record, and the stamp is dropped, so
    # a start before the restage completes walks every record again.
    monkeypatch.setattr(cards, 'DERIVATION', before + '.rule')
    monkeypatch.setattr(rules, 'START_SETTLED_VERSION', rules.START_SETTLED_VERSION + 1)
    host = host_on(root)
    assert restaging(host) and read_at_start(host) == ('whole', 100) and stamp(host) is None
    close(host)
    host = host_on(root)
    assert restaging(host) and read_at_start(host) == ('whole', 100) and stamp(host) is None
    settle(host)
    assert stamp(host) == today()
    close(host)
    host = host_on(root)
    assert read_at_start(host) == ('index', 0)
    close(host)


def test_a_restage_beside_another_writer_walks_and_selects_what_it_touched(tmp_path, monkeypatch):
    """A derivation restage with a repair beside it (another writer rewrote a record): the start walks that record
    alone, and the card selections answer it by the rule while its card is behind (Host.cards_where)."""
    root = tmp_path / 'state'
    build(root, 120)
    host = host_on(root)
    settle(host)
    close(host)
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        sid, text = db.execute("SELECT sid, record FROM sessions WHERE record NOT LIKE '%\"archived\"%' "
                               'ORDER BY rowid LIMIT 1').fetchone()
        db.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (sid, json.dumps({**json.loads(text),
                                                                                    'role': 'Manager'})))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(cards, 'DERIVATION', cards.DERIVATION + '.body')
    host = host_on(root)
    try:
        assert restaging(host) and not host.catalog.ready and host.catalog.start_basis()[1] == [sid]
        assert read_at_start(host) == ('index', 1) and host.start_noted is None  # what the writer touched, alone
        managers = sorted(s for s, t in host.store.db.execute('SELECT sid, record FROM sessions')
                          if json.loads(t).get('role') == 'Manager')
        assert host.cards_where("role='Manager'") == managers == [sid]
        settle(host)
        assert host.cards_where("role='Manager'") == [sid] and stamp(host) == today()
    finally:
        close(host)


def test_nothing_vouches_for_a_forced_restage_or_records_rewritten_in_place(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    build(root, 120)
    host = host_on(root)
    settle(host)
    host.catalog.rebuild(all=True)  # an operator's restage of every card, stopped before it completes
    close(host)
    host = host_on(root)
    assert restaging(host) and host.catalog.start_basis() is None and read_at_start(host) == ('whole', 40)
    assert stamp(host) == today()  # still true of the cards: the forced restage changes no rule
    settle(host)
    close(host)
    # Store.migrate rewrote records in place (their rowids kept), beside a derivation bump the stamp would vouch for
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('migration_unit2', ?)", (json.dumps({'at': 1, 'moved': 3}),))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(cards, 'DERIVATION', cards.DERIVATION + '.body')
    host = host_on(root)
    try:
        assert restaging(host) and host.catalog.start_basis() is None and read_at_start(host) == ('whole', 40)
    finally:
        close(host)


def rule_digest():
    """The digest of the code ``start_settled``'s answer comes from: its own body, ``START_UNSETTLED_FIELDS``, and the
    two rules it calls, each without docstrings or comments (so a reworded docstring changes nothing)."""
    from claude_headless import settlement, supervision
    parts = []
    for function in (rules.start_settled, settlement.owner_proved_gone, supervision.quota_halt_active):
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        for node in ast.walk(tree):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
                    and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body = node.body[1:]
        parts.append(ast.dump(tree))
    parts.append(repr(rules.START_UNSETTLED_FIELDS))
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()[:16]


def test_the_version_names_its_rule():
    """A change to what ``start_settled`` answers needs ``START_SETTLED_VERSION`` (and ``RULES_VERSION``) bumped, or a
    restage start would trust cards judged by the old rule."""
    digest = rule_digest()
    assert RULE_DIGESTS.get(rules.START_SETTLED_VERSION) == digest, (
        "rules.start_settled's answer may have changed (its clauses, START_UNSETTLED_FIELDS, "
        "settlement.owner_proved_gone or supervision.quota_halt_active): bump rules.START_SETTLED_VERSION and "
        f"rules.RULES_VERSION, then record {rules.START_SETTLED_VERSION + 1}: {digest!r} in RULE_DIGESTS")
