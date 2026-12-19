# Engine Room requirements

For the full Windows and WSL setup, follow the [ordered install guide](docs/install.md).
Checks below are for the machine you are setting up, not commands to install or update anything.

## Windows

| Requirement | Used by | Check |
|---|---|---|
| Windows with WSL 2, an Ubuntu distribution with systemd, and Windows interop | Both runtimes, system and user timers, and launching Windows tools from WSL | `wsl.exe --list --verbose` shows the intended distribution at version 2; verify PID 1 in the install guide |
| Windows PowerShell 5.1, Task Scheduler and `conhost.exe` | The sign-in task and the backup and tripwire watchers; the watchers use `conhost --headless` | In `powershell.exe`, `Get-Command Get-ScheduledTask,conhost.exe` |
| PowerShell 7 (`pwsh.exe`) | NEXUS setup and the daemon launch from the reboot script | From WSL, `pwsh.exe --version` |
| Git for Windows and Windows `uv` | NEXUS's Windows deployment installer; it provisions its own base Python and environment | In PowerShell 7, `Get-Command git,uv` |
| Chrome, a Workflowy account and the unpacked NEXUS GLIMPSE extension | Broker tab connection, live Workflowy tools, and the Manager App browser | In NEXUS, `system.broker.status` shows the signed-in Workflowy endpoint |
| Selected NEXUS Workflowy MCP deployment and its Workflowy API key | Windows HTTP daemon on 8766 and its local broker; the WSL clients use the daemon's broker token file | `system.ping` from WSL reports the selected Windows daemon |
| WezTerm | The attended WSL shell for setup and browser-based provider sign-ins | Open an Ubuntu login shell in WezTerm |
| Tailscale on Windows and the phone, for phone access | The standard phone route through Tailscale Serve; not needed for the desktop App alone | In Windows, `tailscale serve status` shows HTTPS mappings to port 9911 (Manager App) and port 8505 (HTML reports) |

The Windows tasks are run under the signed-in user, not as Administrator. The
first Windows/WSL setup and NEXUS firewall approval are attended steps.

## Ubuntu packages

In WSL, as the setup user after configuring sudo:

```bash
sudo -n apt-get update
sudo -n apt-get install -y ca-certificates curl gh git iproute2 jq python3 ripgrep sqlite3 xz-utils
```

| Package | Used by | Check |
|---|---|---|
| `ca-certificates` | HTTPS trust for Git, downloads and provider clients | `test -s /etc/ssl/certs/ca-certificates.crt` |
| `curl` | Bootstrap downloads and the reboot script's HTTP checks | `curl --version` |
| `gh` | GitHub sign-in for the private checkouts and companion pushes | `gh auth status --hostname github.com` |
| `git` | Checkouts, upgrade source checks and local Git backup | `git --version` |
| `iproute2` | `ip` for the WSL gateway and `ss` for OpenCode listener checks | `command -v ip ss` |
| `jq` | The boom question's JSON receipt recipe in [the operator reference](docs/REFERENCE.md#the-boom) | `jq --version` |
| `python3` | The WSL launchers and stdlib services; the known setup uses Ubuntu 24.04's Python 3.12 (the tripwire needs 3.11 or newer for `tomllib`) | `/usr/bin/python3 -c 'import sqlite3, tomllib'` |
| `ripgrep` | The `rg` search workflow in the agent instructions | `rg --version` |
| `sqlite3` | Operator inspection and recovery; the services themselves use Python's `sqlite3` module | `sqlite3 --version` |
| `xz-utils` | Unpack the official WSL Node `.tar.xz` | `xz --version` |

Keep the normal Ubuntu base: `bash`, `coreutils`, `findutils`, `grep`, `sed`,
`mawk` or another `awk`, `tar`, `gzip`, `procps`, `tzdata`, and `util-linux`.
The [connection setting](docs/install.md) uses `sysctl` from `procps`;
`tzdata` supplies the local timer schedules, and `util-linux` supplies `flock`
and `setsid`. Check with `command -v bash sha256sum find grep sed awk tar gzip ps sysctl flock setsid`
and `test -r /usr/share/zoneinfo/UTC`.
The distro also supplies `systemd`, `systemctl`, `loginctl`, `busctl`,
`journalctl` and `sudo`; check
`systemctl --user list-timers --all` and `sudo -n true` after step 2 of the guide.
The command memory cap uses `busctl`, `journalctl` and cgroup v2 with the
memory controller available. Check `command -v busctl journalctl` and
`grep -w memory /sys/fs/cgroup/cgroup.controllers`. It needs no extra APT package.
The tripwire uses Linux inotify directly through libc, not `inotify-tools`.
Windows interop supplies `wslpath`, `powershell.exe` and `schtasks.exe`; check
`command -v wslpath powershell.exe schtasks.exe` from WSL.

## WSL runtimes and checkouts

| Requirement | Used by | Check |
|---|---|---|
| Native [OpenCode](https://opencode.ai/) in `~/.opencode/bin`, on the version verified for the harness | Agent runtime, background service and provider logins | `~/.opencode/bin/opencode --version` |
| Native [Claude Code](https://code.claude.com/docs/en/setup) in `~/.local/bin`, with a Claude Max login | Claude host and Manager seats | `~/.local/bin/claude --version`; sign-in is checked separately in the install guide |
| Official Antigravity (`agy`) CLI in `~/.local/bin`, with one native Neon login | Antigravity (Neon) host executions and quota reads (`OC_AGY_BIN` overrides) | `~/.local/bin/agy --version`; `oc.sh neon_switch check` |
| [Node.js](https://nodejs.org/en/download) Linux tarball, verified against the release checksums, with `node`, `npm` and `npx` on the WSL PATH | Node-based MCPs and the Codex CLI for ChatGPT quota reporting | `node -p 'process.platform'` says `linux`; `command -v node npm npx` must not point into the Windows Node install |
| WSL [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and `uvx` in `~/.local/bin` | Build the NEXUS WSL environment and run WSL Python tools | `uv --version` |
| NEXUS's `.venv-wsl` with its SDK dependencies | `oc.sh` on Workflowy-backed commands; not a second WSL daemon or a new companion virtualenv | From the NEXUS clone, `.venv-wsl/bin/python -c 'import mcp, fastmcp'` |
| Private companion, NEXUS, `manager-sessions` and `quick-worker` checkouts in the standard layout | The CLI and App, the NEXUS integration and shared assets, the Manager launch folder, and quick-worker instructions used by the agent builder | `git -C <checkout> rev-parse --show-toplevel` for each |
| `@openai/codex` installed with WSL npm, for ChatGPT quota meters | The separate Codex account homes behind usage reporting and allocation; not the OpenCode login | `codex --version` |

Provider keys and browser approvals, account bindings, the Manager Library,
and the Workflowy Manager Sessions and Program Conductor Toolkit are setup
inputs, not packages. The [install guide](docs/install.md) puts them in order.

## Optional tools and services

| Requirement if used | Used by | Check |
|---|---|---|
| `ssh-mcp` from WSL npm, A100 profile and permitted SSH key; `openssh-client` for direct shell SSH | The A100 MCP and direct remote work, not local Manager operation | OpenCode reports the `ssh-gpu1` MCP connected (setup checklist [ap:MESGYS] row 4) |
| WSL `cloudflared`, Ubuntu `python3-jwt` and `python3-cryptography`, and the matching Cloudflare Access application | A second phone door, separate from Tailscale; the App validates Access tokens using PyJWT with RSA support in its system Python | `systemctl is-active cloudflared && /usr/bin/python3 -c 'from jwt.algorithms import RSAAlgorithm'` |
| SyncBack Pro and Backblaze on Windows | Dan's separate off-machine copy of the Manager Library; not installed by the WSL backup | Check the latest Library mirror and upload in those apps ([ap:SDSOWU]) |
| ElevenLabs API access | Manager App dictation and Read Aloud; local chat does not depend on it | Try a short dictation and Read Aloud in the App after adding the keys |
| Git for Windows and Windows Python for optional local commit hooks | Optional repo-specific pre-commit hooks, not the Engine Room delete guard | `python --version` in Windows |

Development and diagnostics are not runtime prerequisites.
[`scripts/run_tests.sh --setup`](scripts/run_tests.sh) (for companion tests)
uses Ubuntu's `python3-venv`; check `python3 -m venv --help`. It manages its
own dependencies, not a replacement for `.venv-wsl`. The App's
[browser checks](transcription-pane/README.md#checks) have their own driver.
