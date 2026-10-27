"""Small private launch/ownership receipt; never a selector or session cache."""
import os
from pathlib import Path
import time


def write_start_receipt(root, socket_path, *, operation_id=None, start_token=None,
                        phase='initializing', account=None, error=None):
    from .accounts import _write, selector_snapshot
    from .host import witness
    value = {'schema': 'claude-host-start/1', 'operation_id': operation_id, 'start_token': start_token,
             'state_root': str(root), 'socket_path': str(socket_path), 'host_pid': os.getpid(),
             'process_witness': witness(os.getpid()), 'account': (
                 selector_snapshot()['account'] if account is None else account),
             'phase': phase, 'observed_at': time.time(), 'error': error}
    _write(Path(root) / 'host-start-receipt.json', value)
    return value
