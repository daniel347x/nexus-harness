# Install the Engine Room on a new Windows machine

Start here. This is the ordered setup for the existing Engine Room layout, not
a migration or an unattended installer. Use the commands in the indicated
shells. Each installer still owns its own files and tasks. Opening the Manager
App does not install any of them.

Use the root [requirements list](../REQUIREMENTS.md) for what to install in each
OS. The author's Workflowy setup checklist [ap:MESGYS] is the private index to the component
runbooks; [ap:813C0E] is the fuller operational check after setup.

1. **Windows · install WSL and desktop tools.** Install WSL and Ubuntu
   (`wsl.exe --install -d Ubuntu` from an elevated PowerShell if WSL is absent;
   follow Windows' reboot prompt). The known base is Ubuntu 24.04. Open
   Ubuntu once and create the WSL user. The stock layout uses `daniel347x`:
   the Claude host's binary and the backup's home paths refer to that user.
   Install the Windows tools in [Requirements](../REQUIREMENTS.md#windows).
   Use the same Windows login for Chrome, NEXUS and the scheduled tasks.
   **Check:** `wsl.exe --list --verbose` lists `Ubuntu` as version `2`.

2. **WSL · choose the setup user, enable systemd and configure sudo.** In
   `/etc/wsl.conf` set `[boot]` → `systemd=true` and `[user]` →
   `default=<your WSL user>`, preserving other settings. Use the validated
   `wsl.exe -d Ubuntu -u root` sudoers procedure in checklist [ap:MESGYS] §10.
   Install `/etc/systemd/system.conf.d/90-oom-continue.conf`, owned by `root:root`,
   mode `0644`, containing `[Manager]` and then `DefaultOOMPolicy=continue` on
   the next line. Apply both files at the planned first WSL re-entry:
   from Windows, `wsl.exe --terminate Ubuntu`, then open Ubuntu again. Do
   this before starting the harness. Run `sudo -n loginctl enable-linger "$USER"`
   so the user timers can run without an open WSL terminal.
   **Check:** `ps -p 1 -o comm=` says `systemd`; `id -un` is the setup user;
   `sudo -n true` succeeds; `loginctl show-user "$USER" -p Linger` says
   `Linger=yes`. Both `systemctl show -p DefaultOOMPolicy` and
   `systemctl show init.scope -p OOMPolicy` should say `continue`.

3. **WSL · packages, GitHub and checkouts.** Run the one APT recipe in
   [Requirements](../REQUIREMENTS.md#ubuntu-packages). Sign into WSL `gh`
   (`gh auth login`, HTTPS, authenticate Git; [ap:0YTTJE]). Use the existing
   `E:\__daniel347x\__Dan_Root\__repos` layout. In WSL:

   ```bash
   R=/mnt/e/__daniel347x/__Dan_Root/__repos
   mkdir -p "$R"
   # Public repositories (cloned into the local folder names the scripts expect):
   [[ -e "$R/opencode-companion/.git" ]] || gh repo clone "daniel347x/nexus-harness" "$R/opencode-companion"
   [[ -e "$R/workflowy-nexus-mcp-tools/.git" ]] || gh repo clone "daniel347x/workflowy-nexus" "$R/workflowy-nexus-mcp-tools"
   # Optional private workspace folders (create your own locally): manager-sessions, quick-worker
   C="$R/opencode-companion"
   oc() { bash "$C/scripts/oc.sh" "$@"; }
   ```

   Clone only the missing checkouts if some are already there. The steps below
   assume that layout, the `Ubuntu` distro name and the setup user that owns
   the WSL files. Use the same WSL login shell for the `oc` shorthand.
   **Check:** `gh auth status --hostname github.com` and the checkout checks in
   [Requirements](../REQUIREMENTS.md#wsl-runtimes-and-checkouts).

4. **WSL · install the dead-connection setting.** Run
   `oc net_sysctl --install` as the setup user. It uses `sudo -n`, writes
   and applies the maintained WSL drop-in, and needs no restart. It bounds
   dead network connections, not silent model turns. This command uses
   system Python and does not need either runtime or the NEXUS SDK.
   **Check:** `oc net_sysctl --status` exits 0 when the file and live setting
   are in place. See [Dead connections](REFERENCE.md#dead-connections-ocsh-net_sysctl)
   and checklist [ap:MESGYS] row 17.

5. **Windows · install and connect NEXUS.** Follow the NEXUS checkout's
   `docs/DEPLOYMENT.md` (*First adoption* and *Start when no daemon is running*):
   set up the Workflowy API key using that page's supported source. It must be
   available to the same Windows user at subsequent sign-ins too. In
   PowerShell 7, run `.\scripts\Update-WorkflowyNexus.ps1 -Revision main`, then
   `.\scripts\Start-WorkflowyNexusDaemon.ps1`. Windows Git must have access to
   the source selected for Update. Approve the first Windows firewall prompt
   at the desktop. Follow `workflowy-glimpse-cache/DEPLOYMENT.md` to load that
   directory unpacked into Chrome, then sign into Workflowy in that profile.
   **Check:** `system.ping` reports the selected daemon commit, and
   `system.broker.status` shows the real Workflowy tab. See [ap:60JURN] and
   [ap:P3M192].

6. **WSL · install the runtimes and the existing SDK environment.** Follow
   [Requirements](../REQUIREMENTS.md#wsl-runtimes-and-checkouts), setup checklist
   [ap:MESGYS] rows 1 and 5, and Claude setup [ap:O85CA0]. Put
   `~/.local/bin` and `~/.opencode/bin` on the login shell's PATH, ahead of
   Windows shims. For OpenCode use the release verified for the harness
   ([ap:LDBMXC] §2). The pinned install is
   `curl -fsSL https://opencode.ai/v2/install | bash -s -- --version X.Y.Z --no-modify-path`;
   replace `X.Y.Z` with that version. Unpack the checksum-verified Linux Node
   tarball under `~/.local` and put its `bin` on this PATH, or link `node`,
   `npm` and `npx` into `~/.local/bin`. For the quota meters run
   `npm install -g @openai/codex` with the WSL npm; install `ssh-mcp` the
   same way only if using A100. If using links rather than the tarball's `bin`
   on PATH, also link the installed npm executables into `~/.local/bin`.
   From the **NEXUS** clone:

   ```bash
   UV_PROJECT_ENVIRONMENT=.venv-wsl uv sync --python /usr/bin/python3
   .venv-wsl/bin/python -c 'import mcp, fastmcp'
   ```

   This is the environment `oc.sh` already looks for. Do not build a Windows
   `.venv` from WSL or start a second daemon. **Check:** use the runtime and
   Node platform checks in [Requirements](../REQUIREMENTS.md#wsl-runtimes-and-checkouts).

7. **Both · set machine-specific paths and storage before starting services.**
   In `config/opencode.json`, verify the `workflowy` MCP URL is the Windows
   address **as reached from WSL**, and its `{file:…}` reference points at the
   actual Windows user's `broker_token`. Check the WSL gateway with
   `ip route show default` for NAT; don't copy yesterday's IP or Windows profile
   name. If using A100, check that MCP's WSL command and profile too. The master
   config lives in the repo, not the installed OpenCode copy ([ap:LDBMXC] §2).
   The Claude host has its own default Windows token-file path in
   `scripts/claude_headless/launch.py`. If that path does not match, use its
   supported `WORKFLOWY_MCP_BEARER` override in the host's launch environment,
   without printing or committing the token.
   Prepare the Manager Library on E:, with distinct `history` and `workflowy`
   destinations. Verify `config/session-history.json`, the GLIMPSE extension's
   **Options → Archive folder**, and the user, home and backup roots in
   `config/backup.json`. The sign-in script and the tripwire also assume the
   stock drive and checkout layout; a different layout needs matching
   component settings, not just a different working directory. For a move,
   restore the Library and marks as in [ap:83WM6D], not over a fresh ★ store.
   Only if there has never been a star store, run `oc marks cutover --fresh-start`
   after the CLI can reach NEXUS (step 8) and before starting the App.
   **Check:** the configured folders are the intended actual destinations;
   NEXUS `system.archives.list` reads the intended Workflowy archive folder.

8. **WSL · first OpenCode service and proxy start.** From the companion root,
   in a WSL login shell, run `bash scripts/restart_oc_server.sh` **for the cold
   first start, when neither OpenCode nor the proxy is running**. It probes the
   master config, installs the worker instructions, plugins and agents, and
   starts the proxy and the registered OpenCode service with its loopback
   settings. `--activate` is for updating a running service without replacing
   it, not for installing into an absent service. On an existing installation,
   leave the running processes alone and use
   [the lifecycle guide](server-lifecycle.md) for deliberate changes.
   The delete guard ships enforcing with the OpenCode plugin and the Claude
   host; there is no switch step. **Check:** `opencode service status`, ports
   4096 and 4097, and `workflowy` connected in the startup receipt.
   `oc delete_guard status` shows `enforce`. Never print the service password
   or the raw credential endpoint.

9. **WSL and browser · sign in and bind the accounts.** For OpenCode, use
   `opencode auth login` and the provider methods in [ap:6OR1G0]. Retrieve
   required keys from the local Keys Dock (`a01027c6`), not from the repo.
   Use **Sign in with ChatGPT** for OpenCode and the private-server procedure
   for a second ChatGPT login; Codex device sign-in is separate and is for
   the usage meters. Follow [ap:MESGYS] row 2b to bind its account homes to the
   OpenCode credential labels. For Claude, `claude auth login --claudeai`,
   verify Max, and follow rows 9 and 9b for the intended labels, browser
   approvals and annual tokens. For interactive Claude against shared native
   history, retain `"cleanupPeriodDays": 3650` in `~/.claude/settings.json`
   without replacing other settings; the host supplies its own retention.
   **Check:** `opencode auth list`, `claude auth status`, and
   `oc usage --provider chatgpt --list-accounts` if using those meters.

10. **WSL · Claude host and Manager App.** Run `bash scripts/claude_host.sh start`
    and check `printf '{}' | bash scripts/claude_host.sh call health`.
    For the phone, set up Tailscale in Windows
    (`tailscale serve --bg http://127.0.0.1:9911`) and join the phone to the
    tailnet. Set the actual Serve origin and login in
    `~/.config/opencode-companion/pane-remote.json` before starting the App.
    The optional Cloudflare door has its own setup. See [ap:UPYN76],
    [ap:JIE6CI] and the [App guide](../transcription-pane/README.md#remote-manager-app-access-through-tailscale-serve-optional-off-by-default).
    For voice features set the ElevenLabs keys as in checklist row 16. Run
    `bash transcription-pane/start.sh`; the History sweep is built into the App,
    not a separate scheduled task. **Check:** the host returns health, the
    desktop App answers at `http://127.0.0.1:9911`, and `/m` opens on the phone
    if configured.

11. **WSL · system and user timers.** First install the validated
    `91-wsl-backup` sudoers rule from [Backup → Install](backup.md#install-once-per-machine)
    for the setup user and applicable local paths, and the mail workers' rule
    `scripts/sudoers/92-oc-mail-workers` (only the three literal
    `systemctl start --no-block oc-mail-<runtime>.service` commands; no wildcards).
    Install the mail rule once per machine by root bootstrap, from Windows
    PowerShell with the stock user and checkout path:

    ```powershell
    wsl.exe -d Ubuntu -u root -- bash -c "sed 's/@USER@/daniel347x/' /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/sudoers/92-oc-mail-workers > /etc/sudoers.d/92-oc-mail-workers.tmp && visudo -cf /etc/sudoers.d/92-oc-mail-workers.tmp && install -o root -g root -m 0440 /etc/sudoers.d/92-oc-mail-workers.tmp /etc/sudoers.d/92-oc-mail-workers && rm /etc/sudoers.d/92-oc-mail-workers.tmp"
    ```

    Replace `daniel347x` with the setup user and the checkout path with this
    machine's. `visudo -cf` must print `parsed OK`; the installed file is
    `root:root`, mode `0440`. Both rules are installed once per machine; a later
    `oc.sh engine install` never writes `/etc/sudoers.d`.

    Run these as that user:

    ```bash
    oc backup init
    oc backup units --install
    oc archive_schedule --install
    oc usage_db timers --install
    oc strands --install
    oc upgrade_watch --install
    oc base_warm install
    oc engine install
    sudo systemctl start oc-engine
    oc export run
    oc export timer --install
    oc mem timers --install
    oc vitals --install
    ```

    Backup setup includes History's 15-minute capture. For that pair alone
    use `oc history install-capture`. `oc base_warm install` enables
    `oc-base-warm.timer`, which keeps native Claude fork bases warm (one tiny
    cache-read call after 50 quiet minutes; it enrolls nothing by itself;
    [Claude host](claude-headless-host.md)); check it with `oc base_warm status`.
    `oc engine install` writes the Engine Room's engine and its units:
    `oc-engine.service` (the keeper: it wakes the standing agents for their duties,
    sends the inbox's batch, watches every program and replaces a dead standing agent;
    [Reference](REFERENCE.md#standing-agent-seats-and-recovery)), enabled at boot
    but not started, hence the `systemctl start`; the three on-demand mail worker
    templates `oc-mail-{claude,opencode,antigravity}.service` (written `0644`,
    deliberately never enabled: a mail send starts them on demand through the
    `92-oc-mail-workers` rule), each carrying
    `ConditionPathExists=!/var/lib/oc-tripwire/halt.lock`; and it starts
    three timers:
    `oc-engine-check.timer`, which every minute tells the primary Manager when the
    keeper stops passing or a background job keeps failing,
    `oc-engine-daily.timer`, the daily pass: at 11:30 UTC one fresh Claude seat
    looks over the background jobs, may fix their documentation (never a script)
    and tells the inbox when something is really wrong, and
    `oc-desk-sweep.timer`, the Desk's recovery sweep: every minute it acts on
    what the Desk store says is due (offer transfers,
    abandoned runs and explain runs), watched by the engine check with the other
    background jobs. Before it writes a unit, `oc engine install` runs the
    read-only `sudo -n -l` preflight for the three literal worker starts and
    stops, changing nothing, when the rule is missing or does not cover them,
    naming the root bootstrap command above; it never writes `/etc/sudoers.d`
    over `sudo -n`. On a release that changes the engine's schema floors
    (`min_writer_version`/`min_reader_version`, both `DEFAULT 0`), activate in
    exactly this order: Manager App V1
    (`bash transcription-pane/start.sh restart --max 1800`, then wait for
    `GET :9911/api/pane-quiet`) → Manager App V2
    (`bash manager-v2/start.sh restart`, then `GET :9912/api/v2/health` with
    `engine_fds == 0`) → `oc engine install` (writes every unit, including
    `RestartPreventExitStatus=75` on `oc-engine.service`) →
    `oc engine restart --json` then `oc engine status --json` → Claude/Neon
    host warm restart. Each older process keeps working until its turn:
    additive steps never lock it out, while a breaking floor fails closed
    (CLI exit `75`, App HTTP `503`, keeper exit `75` and no restart loop)
    instead of writing through a stale build.
    Check the engine's own units with `oc engine status`;
    `oc engine daily --dry-run` prints what the pass looks at and starts
    nothing. `oc export run` creates the nexus-data
    repository (every program in Git, [nexus-data](nexus-data.md)); its timer is
    installed **off** and runs only after `oc export timer --on`, on the owner's
    word. The separate Manager memory pairs, `oc-mem-ingest` (:13, :28, :43,
    :58) and `oc-mem-claims` (hourly at :30 UTC; one finished run a claims day,
    from 12:30 UTC), are also installed without enabling
    them. Check the memory paths and source handles in `config/memory.json`
    and the user's `~/.config/opencode-companion/memory.json` overlay.
    The first `oc mem ingest` fills the index; hosted embeddings use the
    saved OpenCode OpenRouter credential, and the claim writer uses the
    Claude host. After the first fill, `oc mem timers --on` enables both;
    `--off` stops both. See [Manager memory](memory.md#the-two-timers).
    `oc vitals --install` starts `oc-vitals.timer`: one record a minute of the
    machine, the Claude host, OpenCode and the Workflowy daemon, read with
    `oc vitals` ([System vitals](vitals.md)).
    For HTML reports and phone links, also follow the separate
    [report server setup](nexus-data.md#report-server-one-time-setup);
    neither the export installer nor the reboot script installs that user unit.
    **Check:** `oc backup units`, `oc history status`,
    `oc archive_schedule --status`, `oc engine status`, `oc export status`,
    `oc mem timers --status`, `oc vitals --status`, `systemctl --user list-timers --all` and
    `systemctl --user is-active oc-phone-links`. On a fresh install, a registered
    timer can be healthy before its first run; check the run result once due
    (`oc backup status` for the backup).
    These backups end on E:. A copy off this machine (another disk, the cloud)
    is not part of this system and not an install step: it is recommended, set
    up with your own tools, pointed at the Manager Library ([ap:SDSOWU]).

12. **WSL · per-session memory cap and its watcher.** Run `oc memory_cap --install`
    and check `oc memory_cap --status`: the watcher should be active and the
    shared high, maximum and swap values should read 160, 192 and 24 GiB.
    Follow [Memory cap → One-time installation](command-memory-cap.md#one-time-installation)
    for OpenCode activation and the Claude launch boundary. The system OOM
    setting in step 2 is separate; it is not the per-session cap.

13. **Both · sentinel tripwire.** Follow [Tripwire → First-time setup](tripwire.md#first-time-setup-on-a-fresh-machine).
    Check that the configured watch folders actually exist. The stock list
    includes extra Claude account homes and `samplemealplan/.git`; do not make
    fake repositories or account homes. If you need a different list on a
    new install, `oc tripwire install --mode halt --dest <staging-dir>`
    produces the starter `etc/oc-tripwire/sentinels.toml` without activation.
    Edit `folders` and `windows_folders` there to match this machine and install
    that TOML as root at `/etc/oc-tripwire/sentinels.toml` before the real setup;
    the real installer preserves the lists. Run `oc tripwire install --mode halt`
    once, then `oc tripwire place`. The installer starts the WSL watcher
    and registers and starts `oc-tripwire-e` as the signed-in Windows user.
    It is not a status command: a repeat restarts the WSL watcher and
    re-registers the Windows task. **Check:** `oc tripwire status` ends
    *All sentinels present and watched.*

14. **Windows · watchdog and enabled sign-in task.** From the companion root
    in Windows PowerShell 5.1, as your normal Windows user:

    ```powershell
    .\scripts\windows\wsl_backup_watchdog.ps1 -Install
    .\scripts\windows\start_after_reboot_task.ps1 -Install
    ```

    These register the watchdog and the sign-in startup as standard setup
    steps. `-Install` registers the sign-in task enabled; if it is already
    registered but disabled, use `-Enable` on that script instead. If Windows
    script execution policy blocks these repository scripts, use their
    documented `powershell.exe -NoProfile -ExecutionPolicy Bypass -File …`
    invocation, not a machine-wide policy change. **Check:** each script's
    `-Status`; the sign-in task reads `Ready` ([ap:OPEHD6]).

15. **Both · put the Engine Room to work.** The sign-in task runs
    `bash scripts/start_after_reboot.sh` one minute after Windows sign-in
    ([ap:5BMTLI]); run it by hand on the new machine if you want the standing
    seats before the next sign-in. It starts the missing services and recovers
    standing agents; it is not an installer or a primary Manager launch.
    Keep the real Workflowy tab connected, open the App, and use **+ New
    Manager** or resume your existing primary. The Manager Sessions and
    Program Conductor Toolkit are Workflowy outlines: use your existing
    authorized copy, not another local install. **Check:** `oc managers`,
     then the manual quick check in [ap:813C0E]. For the optional project-specific
    local commit hook, see your repository's hook setup. The separate
    dashboard tunnel is an optional local tunnel.
