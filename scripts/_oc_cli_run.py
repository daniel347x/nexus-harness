"""``oc.sh``'s CLI-only stale-build seam (W5-B.6, [ap:RNQJZT]): run one oc_* script as ``__main__``, exit 75 on a StaleBuildError.

Nothing else imports this launcher: pytest, the Manager Apps and the Claude/Neon hosts never run it, so no
``sys.excepthook`` is installed anywhere and no library path changes behaviour. Pure stdlib; it holds no state.
"""
import os
import runpy
import sys


# @beacon[
#   id=oc-cli-run@_oc_cli_run,
#   slice_labels=opc-engine,opc-stores,
#   kind=ast,
#   comment=Run one oc_* script as __main__ exactly as `python script.py` did, and turn ONLY an unhandled StaleBuildError into one stderr line plus exit 75 (RestartPreventExitStatus=75 keeps systemd from restarting ahead of the cutover order). Every other exception and explicit SystemExit passes through unchanged; pytest and the resident hosts never import it.,
# ]
def _oc_cli_run(script: str, argv: list[str]) -> None:
    """Run ``script`` as ``__main__`` with ``argv``, converting one unhandled ``StaleBuildError`` into exit 75."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # the scripts folder, as `python script.py` had it
    sys.argv = [script, *argv]
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit:
        raise
    except BaseException as error:
        stale = False
        try:
            from engine.store import StaleBuildError
            stale = isinstance(error, StaleBuildError)
        except Exception:  # noqa: BLE001 — an unimportable engine leaves the error exactly as it was
            pass
        if not stale:
            raise
        print(f"oc.sh: {error}", file=sys.stderr)
        sys.exit(75)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: _oc_cli_run.py ‹script.py› [args…]", file=sys.stderr)
        sys.exit(2)
    _oc_cli_run(sys.argv[1], sys.argv[2:])
