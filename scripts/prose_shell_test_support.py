"""Shared offline harness for taught commands crossing the real Bash launcher.

The private OC_PY driver keeps each CLI's real parser and domain writer, while a
test's setup replaces only its external transports or live paths. No live service
or real Manager state is reachable from a test's fixture.
"""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import textwrap


WORDS = "Dan's $58 and $0.19 stay literal; `printf unexpected` stays text."
LAUNCHER = Path(__file__).with_name("oc.sh")


def run_prose_command(tmp_path, arguments, setup, *, stdin=WORDS, timeout=30):
    """Run an actual oc.sh command with a quoted heredoc and a private Python driver.

    setup executes after importing the selected CLI as cli, before main(). It can
    install an offline Workflowy transport and inspect its saved state afterwards.
    The driver's normal -c probe delegates to the runner's actual interpreter.
    """
    driver = tmp_path / "python-driver"
    driver.write_text(
        f"#!{sys.executable}\n"
        "import os, runpy, sys\n"
        f"sys.path.insert(0, {str(LAUNCHER.parent)!r})\n"
        "if sys.argv[1:3] != ['-X', 'utf8']:\n"
        f"    os.execv({sys.executable!r}, [{sys.executable!r}] + sys.argv[1:])\n"
        "import importlib\n"
        "from pathlib import Path\n"
        "script, arguments = sys.argv[3], sys.argv[4:]\n"
        "cli = importlib.import_module(Path(script).stem)\n"
        "sys.argv = [script] + arguments\n"
        + textwrap.dedent(setup) + "\n",
        encoding="utf-8",
    )
    driver.chmod(0o700)
    env = {**os.environ, "OC_PY": str(driver), "WORKFLOWY_BROKER_TOKEN": "offline-fixture",
           "WORKFLOWY_MCP_HTTP_DIAL_HOST": "127.0.0.1", "PYTHONDONTWRITEBYTECODE": "1"}
    command = f"bash {shlex.quote(str(LAUNCHER))} {arguments} <<'PROSE_EOF'\n{stdin}\nPROSE_EOF\n"
    result = subprocess.run(["bash", "-c", command], cwd=tmp_path, env=env, text=True,
                            capture_output=True, timeout=timeout)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return result
