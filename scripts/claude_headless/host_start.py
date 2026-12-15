"""Host start admission, clean host environment, and published-source identity lookup."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sys
from typing import Any, Iterator

from . import restart_record


def _identity_from_file(path: str | os.PathLike[str]) -> dict[str, Any] | None:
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
#   comment=Serialize host start admission on <state_root>/restart.lock and initialize host.sqlite3 restart tables via restart_record.ensure_schema; callers already holding restart.lock pass inherited=True.,
# ]
@contextmanager
def start_admission(
    root: str | os.PathLike[str],
    operation_id: str | None = None,
    *,
    inherited: bool = False,
) -> Iterator[None]:
    """Acquire ``restart.lock`` and ensure the ``host.sqlite3`` restart schema before a host start."""
    del operation_id
    if inherited:
        yield
        return
    with restart_record.restart_lock(root):
        restart_record.ensure_schema(root)
        yield


# @beacon[
#   id=opc@clean_host_env,
#   slice_labels=opc-claude-restart,opc-runtime-compat,
#   kind=ast,
#   comment=The environment a host starter passes onward: the caller's minus every name any runtime's namespace claims (service_env.child_environment), so no caller session identity or execution binding reaches a started host.,
# ]
def clean_host_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Return the caller's environment stripped of every runtime session/binding variable."""
    scripts_dir = str(Path(__file__).resolve().parents[1])
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import service_env

    return service_env.child_environment(os.environ if environ is None else environ)[0]
