"""View's writer lookup reads Room only: no hub projection, no #prog-root tag, no engine prefix guess."""
from pathlib import Path
import re

HERE = Path(__file__).resolve().parents[1]
SOURCE = (HERE / 'view_writer.py').read_text()


def test_no_prog_root_or_prefix_or_hub():
    for needle in ('#prog-root', '_backend_of', 'get_hub', 'app_room_hub', 'view_root_context', 'manager_dock',
                   'hub_mark_projection', 'mark_snapshot', 'ready_snapshot', 'refresh_domain_sync'):
        assert needle not in SOURCE, needle
    for prefix in ('cc-', 'agy-', 'ses_'):
        assert f"startswith('{prefix}')" not in SOURCE and f'startswith("{prefix}")' not in SOURCE


def test_every_identity_comes_from_a_room_read():
    """The program, the seat, the socket and the session are Room's own reads, at the request."""
    for call in ('running_sessions', 'program', 'seat', 'session'):  # §2.2 Room.running_sessions
        assert re.search(r"_read(?:\(|_optional\()'%s'" % call, SOURCE), call
        assert re.search(r"room\.%s\(" % call, SOURCE), call
    assert 'Store.reader()' in SOURCE and 'Room.over(store)' in SOURCE


def test_the_open_code_carries_the_one_reader_and_no_second_inventory():
    assert 'opencode_records.read_conversation' in SOURCE
    assert 'oc_client' not in SOURCE.split('from oc_client import msg_tools')[0]
    assert SOURCE.count('from oc_client import msg_tools') == 1


def test_the_deleted_writer_sources_name_is_replaced_by_a_named_room_adapter():
    import view_writer
    assert hasattr(view_writer, 'RoomWriterSources') and not hasattr(view_writer, 'WriterSources')
    assert 'class RoomWriterSources' in SOURCE
    assert 'self._copies' not in SOURCE, 'no cached owner state on the adapter'
