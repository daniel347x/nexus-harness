"""The shared on-disk Neon projection changes call display, never prose or L1 authorship."""
import json
from types import SimpleNamespace
import uuid

import oc_history as history
from adapters import agy_transcript
from claude_headless.agy_delivery import canonical
from memory import l1_history, manager_turns, store as memory_store
from test_neon_tool_steps import (
    FINAL, FOLLOW_UP, HUMAN, INTERMEDIATE, STAMP, tool_rig,  # noqa: F401
)


def expected_turns(rig):
    """The fixture's complete prose, independent of the producer's classification."""
    return [
        {'seq': seq, 'role': role, 'ts': history.stamp_ms(STAMP), 'text': text,
         'id': str(uuid.uuid5(uuid.UUID(rig.sid), canonical([rig.native, step]))),
         **({'model': 'gemini-4-neon-xhigh'} if role == 'assistant' else {})}
        for seq, (step, role, text) in enumerate((
            (0, 'user', HUMAN), (1, 'assistant', INTERMEDIATE),
             (11, 'assistant', FOLLOW_UP), (13, 'assistant', FINAL)))]

def reduce(rig):
    def forbidden(*args, **kwargs):
        raise AssertionError("History may not request stored host conversation pages")
    return history.reduce_antigravity(forbidden, rig.eid, record={
        **rig.record, 'transcript_path': rig.source['transcriptPath'],
        'host_db': str(rig.store.root / 'host.sqlite3')})


def test_history_reduction_turns_unchanged_and_tool_free(tool_rig):
    rig = tool_rig
    reduced = reduce(rig)
    assert reduced.turns == expected_turns(rig)
    assert history.valid_turns(reduced.turns)
    assert json.loads(reduced.witness)['files'][0]['path'] == rig.source['transcriptPath']
    assert json.loads(reduced.witness)['files'][0]['offset'] > 0
    text = history.compact(reduced.turns)
    for excluded in (*rig.outputs.values(), *rig.frames, 'BEGIN TOOL RESULT DATA', 'private thinking'):
        assert excluded not in text


def test_l1_said_excludes_tool_activity(tool_rig, tmp_path):
    rig = tool_rig
    reduced = reduce(rig)
    conv = manager_turns.Conversation(
        'antigravity:' + rig.eid, rig.eid, 'Manager-Session-366-synthetic',
        history.stamp_ms(STAMP), source='live', backend='antigravity', record=rig.record)
    source = SimpleNamespace(conversations=lambda: [conv], turns=lambda _: reduced.turns)
    index = memory_store.open_index(tmp_path / 'memory.sqlite3')
    try:
        docs = l1_history.live_turns(index, sessions=[], agy=source,
                                    now_ms=history.stamp_ms(STAMP) + 60_000)
        assert len(docs) == 1 and docs[0]['author'] == 'dan'
        said = [chunk['text'] for doc in docs for chunk in doc['chunks'] if chunk['class'] == 'said']
        assert said == [HUMAN]
        assert [l1_history.classify_turn(turn).kind for turn in reduced.turns] == ['dan', 'drop', 'drop', 'drop']
        entries = manager_turns.entries(conv, reduced.turns, join_assistant=False)
        assert [(entry.who, entry.text) for entry in entries] == [
            ('dan', HUMAN), ('manager', INTERMEDIATE), ('manager', FOLLOW_UP), ('manager', FINAL)]
        assert index.execute('SELECT count(*) FROM docs').fetchone()[0] == 0
    finally:
        index.close()


def test_intermediate_prose_survives_before_tool_carrier(tool_rig):
    rig = tool_rig
    rows = agy_transcript.read_session(rig.eid, record={
        **rig.record, 'transcript_path': rig.source['transcriptPath']})['rows']
    assert rows[1]['text'] == INTERMEDIATE and rows[1]['kind'] == 'assistant' and rows[1]['calls'] == []
    assert rows[2]['text'] == '' and len(rows[2]['calls']) == 1 and rows[2]['kind'] == 'assistant'
    assert rows[13]['text'] == FINAL and rows[13]['calls'] == []
    reduced = reduce(rig)
    assert [turn['text'] for turn in reduced.turns] == [HUMAN, INTERMEDIATE, FOLLOW_UP, FINAL]
