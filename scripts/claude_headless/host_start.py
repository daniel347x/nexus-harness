"""Small private launch/ownership receipt; never a selector or session cache."""
import os
from pathlib import Path
import sys
import time
from contextlib import contextmanager

_UNSET = object()

def _identity_from_file(path):
    try:
        import published_source
    except ModuleNotFoundError:
        scripts_dir = str(Path(__file__).resolve().parents[1])
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import published_source
    return published_source.identity_from_file(path)


# @beacon[
#   id=opc@start_admission,
#   slice_labels=opc-host-core,opc-claude-restart,
#   kind=ast,
#   comment=Admits an external host start against existing physical-transition ownership using owed operation rows; inherited driver starts retain their already-admitted lock and operation identity.,
# ]
@contextmanager
def start_admission(root, operation_id=None, *, inherited=False):
    """External starts honor existing transition ownership; admitted driver children don't relock it.

    The driver already holds the exclusive transition lock across its maintained starter.
    A plain start/serve uses the existing shared gate and reports any durable unfinished R,
    not a second physical transition after its coordinator died. No new lock/lease is added.
    It judges only the operation rows that can still be pending (``read_operations_owed``: the agenda's
    ``transition`` entries and the rows written past its position, each by key; every row on a store without that
    position), never decoding the rest of history ([ap:BQKQDF] 128(2)): exactly as strict as reading them all.
    """
    if operation_id or inherited:
        yield
        return
    from .accounts import transition_lock
    from .restart_state import read_operations_owed, physical_pending
    with transition_lock(root=root, shared=True):
        pending = [row for row in read_operations_owed(root) if physical_pending(row)]
        if pending:
            raise RuntimeError('unfinished physical transition ' + pending[0]['operation_id'] +
                '; use claude_restart.sh --status/--recover with that ID')
        yield


# @beacon[
#   id=opc@clean_host_env,
#   slice_labels=opc-claude-restart,opc-runtime-compat,
#   kind=ast,
#   comment=The environment a detached Claude host worker is spawned with: the caller's minus every name any runtime's namespace claims (service_env.child_environment: Claude's and Antigravity's prefixes, the harness's CC_CONTEXT_/AGY_CONTEXT_ bindings, and the session names of config/native_surface.toml), so a host started from a worker is not a descendant of that worker's binding and the worker's close census can never collect it; PATH, HOME, XDG, credentials and every other name are kept. The host itself builds its environment at its own start, so this rule now covers the launcher alone.,
# ]
def clean_host_env(environ=None) -> dict[str, str]:
    """The caller's environment without any runtime's names (``service_env.child_environment``).

    A detached worker carries no session identity or execution binding onward, and the host it starts builds its own
    environment, so nothing else of the caller reaches it either. Everything outside those namespaces (PATH, HOME,
    credentials, proxy settings) is kept: a census matches a binding by an exact name and value.
    """
    scripts_dir = str(Path(__file__).resolve().parents[1])
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import service_env
    return service_env.child_environment(os.environ if environ is None else environ)[0]


# @beacon[
#   id=opc@write_start_receipt,
#   slice_labels=opc-host-core,opc-claude-restart,
#   kind=ast,
#   comment=Write private claude-host-start/1 receipt to host-start-receipt.json carrying host_pid, process_witness, phase (initializing/bound/initialization_failed), account and published source identity; read by restart.py and start_after_reboot.sh.,
# ]
def write_start_receipt(root, socket_path, *, operation_id=None, start_token=None,
                        phase='initializing', account=None, error=None, source=_UNSET):
    from .accounts import _write, selector_snapshot
    from .host import witness
    resolved_source = _identity_from_file(__file__) if source is _UNSET else source
    value = {'schema': 'claude-host-start/1', 'operation_id': operation_id, 'start_token': start_token,
             'state_root': str(root), 'socket_path': str(socket_path), 'host_pid': os.getpid(),
             'process_witness': witness(os.getpid()), 'account': (
                 selector_snapshot()['account'] if account is None else account),
             'source': resolved_source,
             'phase': phase, 'observed_at': time.time(), 'error': error}
    _write(Path(root) / 'host-start-receipt.json', value)
    return value
