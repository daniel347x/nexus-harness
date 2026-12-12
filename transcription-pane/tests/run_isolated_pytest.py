"""Run pane pytest with a disposable home and the caller's test dependencies."""

import os
from pathlib import Path
import site
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    """Forward pytest arguments and keep the child home private to this run."""
    args = list(sys.argv[1:])
    if "--parallel" in args:
        at = args.index("--parallel")
        workers = args[at + 1]
        args[at:at + 2] = ["-n", workers, "--dist", "worksteal"]
    scratch = Path("/tmp/opencode")
    scratch.mkdir(exist_ok=True)

    env = os.environ.copy()
    # Resolve the installed user-site libraries before replacing HOME.
    user_site = site.getusersitepackages()
    if site.ENABLE_USER_SITE and user_site in sys.path:
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (env.get("PYTHONPATH"), user_site))
        )

    with TemporaryDirectory(prefix="pane-pytest-", dir=scratch) as home:
        env.update(
            HOME=home,
            XDG_CONFIG_HOME=os.path.join(home, ".config"),
            XDG_CACHE_HOME=os.path.join(home, ".cache"),
            XDG_DATA_HOME=os.path.join(home, ".local", "share"),
            XDG_STATE_HOME=os.path.join(home, ".local", "state"),
        )
        code = subprocess.run(
            [sys.executable, "-m", "pytest", *args], env=env
        ).returncode
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    raise SystemExit(main())
