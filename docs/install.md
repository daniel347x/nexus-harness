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
   the next line. Also add the two WSL system drop-ins that have no CLI
   installer: `/etc/sysctl.d/60-oc-inotify-instances.conf` containing
   `fs.inotify.max_user_instances = 1024` (applied with `sudo -n sysctl --system`),
   and `/etc/systemd/journald.conf.d/50-oc-retention.conf` containing `[Journal]`
   and `SystemMaxFiles=1000` (keeps earlier boots across WSL clock jumps).
   Apply the WSL and OOM files at the planned first WSL re-entry:
   from Windows, `wsl.exe --terminate Ubuntu`, then open Ubuntu again. Do
   this before starting the harness. Run `sudo -n loginctl enable-linger "$USER"`
   so the user's systemd instance stays up without an open WSL terminal (all 42
   declared Engine Room units in `config/field_ownership.toml` are system units
   under `/etc/systemd/system/`).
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

   Clone only the missing checkouts if some are already there. Then prepare
   the one-time user-owned published-source store under
   `/var/lib/opencode-companion/runtime` (zero runtime `sudo` afterwards;
   see [How landed code reaches running processes](architecture/opc-runtime-code.md)):

   ```bash
   bash "$C/scripts/source_entry.sh" --prepare
   ```

   The steps below
   assume that layout, the `Ubuntu` distro name and the setup user that owns
   the WSL files. Use the same WSL login shell for the `oc` shorthand.
   **Check:** `gh auth status --hostname github.com`, `oc source status --json`,
   and the checkout checks in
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
   available to the same Windows user at subsequent sign-ins too. Set the
   Windows User-scope broker bind variable so the WSL Manager App can read
   refresh activity on port 8765:

   ```powershell
   [Environment]::SetEnvironmentVariable('WORKFLOWY_BROKER_HOST','0.0.0.0','User')
   ```

   In PowerShell 7, run `.\scripts\Update-WorkflowyNexus.ps1 -Revision main`, then
   `.\scripts\Start-WorkflowyNexusDaemon.ps1`. Windows Git must have access to
   the source selected for Update. Approve the first Windows firewall prompt
   at the desktop. Follow `workflowy-glimpse-cache/INSTALL.md` (and
   `workflowy-glimpse-cache/DEPLOYMENT.md` for troubleshooting) to load
   `workflowy-glimpse-cache/` unpacked into Chrome, open **Extension options →
   Local broker connection** and paste the token from
   `%LOCALAPPDATA%\workflowy-mcp\broker_token`, then sign into Workflowy in
   that profile.
   **Check:** `system.ping` reports the selected daemon commit, and
   `system.broker.status` shows the real Workflowy tab. See [ap:60JURN] and
   [ap:P3M192].

6. **WSL · install the runtimes and the existing SDK environment.** Follow
   [Requirements](../REQUIREMENTS.md#wsl-runtimes-and-checkouts), setup checklist
   [ap:MESGYS] rows 1, 5, 9 and 9c, and Claude setup [ap:O85CA0]. Put
   `~/.local/bin` and `~/.opencode/bin` on the login shell's PATH, ahead of
   Windows shims. Install official Claude Code at `~/.local/bin/claude` and
   official Antigravity (`agy`) at `~/.local/bin/agy` (overridable via
   `OC_AGY_BIN`; updates itself in place, [ap:ABT5BD]). For OpenCode use the release verified for the harness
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
   component settings, not just a different working
   directory. For a move, restore the Library and `engine.sqlite3` as in
   [ap:83WM6D] (marks live in `engine.sqlite3`, not a separate side store).
   **Check:** the configured folders are the intended actual destinations;
   NEXUS `system.archives.list` reads the intended Workflowy archive folder.

8. **WSL · first OpenCode service and payload proxy start.** First create the
   user-owned, writable shared managed-worker native Location:
   `sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755 /var/lib/opencode-companion/quick-worker`.
   This explicit act creates the default OpenCode native Location used by
   quick, cast, standing and daily sessions; it is not a doctrine-install
   prerequisite, and no launch-time directory fallback is added.
   Install the payload
   proxy system unit (`oc-payload-proxy.service`) as the setup user (staging
   first because `proxy/oc_payload_proxy.sh install` writes to `--unit-dir`
   without `sudo` while reading `os.getuid()` for `User=`/`HOME=`):

   ```bash
   bash "$C/proxy/oc_payload_proxy.sh" install --unit-dir /tmp/oc-proxy-unit --no-systemctl
   sudo -n install -m 0644 -o root -g root /tmp/oc-proxy-unit/oc-payload-proxy.service /etc/systemd/system/oc-payload-proxy.service
   rm -rf /tmp/oc-proxy-unit
   sudo -n systemctl daemon-reload
   sudo -n systemctl enable oc-payload-proxy.service
   ```

   Then from the companion root in a WSL login
   shell run `bash scripts/restart_oc_server.sh` **for the cold first start,
   when OpenCode is not running**. It probes the master config (`prompt_composer`
   strict validation plus throwaway server), installs rendered `opencode.json`
   referencing the bound plugin directory, catalog-rendered OpenCode agents,
   and strict `prompt_composer` worker guidance at `~/AGENTS.md` (retained for
   Conductor, TUI and explicit-home readers). The known quick-worker
   `AGENTS.md` at `/var/lib/opencode-companion/quick-worker` is retired when
   present (absent is already retired; the directory is not removed); OpenCode
   quick, cast, Desk and Grill role doctrine is composed at launch and delivered
   as one native `launch-doctrine` entry.
   It removes legacy copied companion plugins while preserving foreign plugins, reloads
   `oc-payload-proxy.service`, and starts the registered OpenCode service with
   its loopback settings. `--activate` is for updating a running service without
   replacing it, not for installing into an absent service. On an existing
   installation, leave the running processes alone and use
   [the lifecycle guide](server-lifecycle.md) for deliberate changes.
   The delete guard ships enforcing with the OpenCode plugin and the Claude
   host; there is no switch step. **Check:** `opencode service status`,
   `systemctl is-active oc-payload-proxy.service`, ports 4096 and 4097, and
   `workflowy` connected in the startup receipt.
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
   For Antigravity (Neon), sign in to one native account and check it with
   `oc neon_switch check` ([ap:MESGYS] row 9c). Save known-good rollback copies
   for both native binaries before their first update:

   ```bash
   bash "$C/scripts/claude_version.sh" mark-good
   bash "$C/scripts/agy_version.sh" mark-good
   bash "$C/scripts/agy_version.sh" check
   ```

   **Check:** `opencode auth list`, `claude auth status`, `oc neon_switch check`,
   `oc native status`, and `oc usage --provider chatgpt --list-accounts` if using those meters.

10. **WSL · Claude host and Manager App.** Run `bash scripts/claude_host.sh start`
    and check `printf '{}' | bash scripts/claude_host.sh call health`.
    For the phone, set up Tailscale in Windows for both the App and HTML reports
    (`tailscale serve --bg http://127.0.0.1:9911` and
    `tailscale serve --bg --https=8505 http://127.0.0.1:8505`) and join the phone to the
    tailnet. Set the actual Serve origin and login in
    `~/.config/opencode-companion/pane-remote.json` before starting the App.
    The optional Cloudflare door has its own setup. See [ap:UPYN76],
    [ap:JIE6CI] and the [App guide](../transcription-pane/README.md#remote-manager-app-access-and-pairing).
    For voice features set the ElevenLabs keys as in checklist row 16. Render
    and install `scripts/systemd/oc-manager-app.service` into
    `/etc/systemd/system/` (the one system `continuous_service` serving both
    desktop/phone V1 and V2 in-process via `source_entry.sh`; no CLI installer):

    ```bash
    sed -e "s|@USER@|$USER|g" -e "s|@HOME@|$HOME|g" -e "s|@REPO@|$C|g" -e "s|@OC_SH@|$C/scripts/oc.sh|g" \
      "$C/scripts/systemd/oc-manager-app.service" | sudo -n tee /etc/systemd/system/oc-manager-app.service >/dev/null
    sudo -n chmod 0644 /etc/systemd/system/oc-manager-app.service
    sudo -n systemctl daemon-reload
    sudo -n systemctl enable oc-manager-app.service
    bash "$C/transcription-pane/start.sh" start
    ```

    **Check:** the host returns
    health, `systemctl is-active oc-manager-app.service` is `active`, the
    desktop App answers at `http://127.0.0.1:9911`, and `/m` opens on the phone
    if configured.

11. **WSL · system units and timers (`config/field_ownership.toml` declares 44 system rows: 36 timer jobs, 5 continuous services and 3 watchdog daemons).**
    First install the validated `scripts/sudoers/91-wsl-backup` sudoers rule from
    [Backup → Installation](backup.md#installation) for the setup user
    and applicable local paths. There is no mail-worker sudoers rule (`oc.sh
    engine install` runs zero sudoers preflight). All 44 declared rows in
    `config/field_ownership.toml` are **system** units under
    `/etc/systemd/system/` (zero user timers), and every timer installer validates each timer against
    `config/field_ownership.toml` through `oc_tripwire.check_timer_registry_for_enable`
    (X-12) before enabling it.

    Run the CLI installers as the setup user (each uses `sudo -n` for
    `/etc/systemd/system/`):

    ```bash
    oc backup init
    oc backup units --install
    oc history install-capture
    oc usage_db timers --install
    oc upgrade_watch --install
    oc base_warm install
    oc login_watch install
    oc session_recover install
    bash "$C/scripts/restart_oc_server.sh" --install-restart-unit
    sudo -n systemctl daemon-reload
    sudo -n systemctl enable --now oc-opencode-restart.timer
    oc engine install
    sudo -n systemctl start oc-engine.service oc-infra-watch.timer oc-engine-daily.timer oc-lifecycle.timer oc-access-heal.timer oc-workflowy-tab.timer oc-windows-watch.timer
    oc export run
    oc export timer --install
    oc mem timers --install
    oc vitals --install
    oc optimizer install
    python3 "$C/scripts/phone_links_server.py" --install-unit
    ```

    What each installer covers:
    - `oc backup units --install` dynamically discovers and installs the 6
      backup system pairs (`wsl-backup-{15m,1h,6h,daily,library,weekly}.{service,timer}`).
    - `oc history install-capture` (`scripts/history_capture_units.py`) installs
      and enables all 4 History/archive/census system pairs:
      `oc-history-capture`, `oc-history-sweep`, `oc-archive-daily`, and
      `oc-census`. Check the daily archive timer with `oc archive_daily --status`.
    - `oc usage_db timers --install` installs and enables the 3 usage-DB system
      pairs (`usage-db-sample`, `usage-db-build`, `usage-db-backup`).
    - `oc upgrade_watch --install` installs `oc-upgrade-watch.{service,timer}`;
      `oc base_warm install` enables `oc-base-warm.{service,timer}` (keeps
      enrolled native Claude fork bases warm; check with `oc base_warm status`);
      `oc login_watch install` installs `oc-login-watch.{service,timer}`;
      `oc session_recover install` installs `oc-session-recover.{service,timer}`
      (act-8 crashed-session continuation); and
      `restart_oc_server.sh --install-restart-unit` writes
      `oc-opencode-restart.{service,timer}` (stop-gated OpenCode restarts) without
      calling `systemctl`, so run the `daemon-reload` and `enable --now` lines
      right after it.
    - `oc engine install` writes all 17 files in `scripts/oc_engine.py::UNITS`:
      `oc-engine.service` (the single-job Mail delivery loop, enabled at boot
      and started via `sudo -n systemctl start oc-engine`, with
      `RestartPreventExitStatus=75`), `oc-engine-alert.service` (the
      `OnFailure=` escalation handler), the 6 system timer pairs
      `oc-infra-watch` (declared-unit infrastructure watch), `oc-engine-daily`
      (daily act-5 check-over), `oc-lifecycle` (engine-fact reconciliation,
      due standing-holder replacement, unseated Desk-run cutoff and inactivity),
      `oc-access-heal`, `oc-workflowy-tab`, and `oc-windows-watch`, and the root
      boot pin `oc-cgroup-ns-pin.service` (PID 1's cgroup namespace for unit
      attestation), plus `oc-opencode.service` and `oc-claude-host@.service`.
      It enables and starts the pin (`enable --now`), reads the pin back and
      exits 2 if it is unreadable, and enables `oc-engine.service` and all 6
      timers without starting them (the cold-setup operator or maintenance-window
      Step 8 restore starts them once services and hosts are ready). Neither
      runtime unit is enabled or started here. The existing
      OpenCode and host launch owners start those units. Check with `oc engine status`;
      preview daily with `oc engine daily --dry-run`.
    - The `oc-lifecycle` timer runs `oc lifecycle run` every five minutes as
      the attested `job:oc-lifecycle`. Inactivity limits come from
      `[lifecycle.idle_s]` and `[lifecycle.idle_s_engine]` in
      `config/seat_roles.toml`; engine overrides take precedence over role limits.
      See [Session lifecycle](architecture/opc-session-lifecycle.md).
    - `oc export run` creates the `nexus-data` repository ([nexus-data](nexus-data.md));
      `oc export timer --install` writes/reloads `oc-export.{service,timer}`
      without enabling or disabling the timer. Read its state with
      `oc export timer --status`; `oc export timer --on` enables it on Dan's word.
    - `oc mem timers --install` writes `oc-mem-ingest.{service,timer}` and
      `oc-mem-claims.{service,timer}` (hourly at :30 UTC; one finished run a
      claims day, from 12:30 UTC) without enabling them. Verify
      `config/memory.json` and `~/.config/opencode-companion/memory.json`, run
      the first `oc mem ingest`, then enable with `oc mem timers --on` (`--off`
      stops both; see [Manager memory](memory.md#claims-deadlines-and-closing)).
    - `oc vitals --install` installs `oc-vitals.{service,timer}` ([System vitals](vitals.md)).
    - `oc optimizer install` installs `oc-optimizer.{service,timer}` (scheduled
      act-5 once-over passes).
    - `python3 "$C/scripts/phone_links_server.py" --install-unit` installs and
      starts `oc-phone-links.service` (system `continuous_service` for HTML
      reports and phone links; [nexus-data](nexus-data.md#html-reports-and-memory)).
    - The remaining 7 declared system timer pairs in `scripts/systemd/` have no
      CLI installer: `oc-allocator-loop`, `oc-standing-recover`, `oc-check-in`,
      `oc-allocator-check-in`, `oc-boom`, `oc-engine-retention`, and `oc-wfsize`
      (with `oc-manager-app.service` in step 10, `oc-payload-proxy.service` in
      step 8, `oc-memory-cap-watch.service` in step 12, and `oc-tripwire.service`
      in step 13 completing all 44 declared `[[units]]` rows). The registry
      names 80 service/timer files; the separate alert unit and non-enabled
      Claude host template bring this installation inventory to 82 files. Render their
      templates into `/etc/systemd/system/` and enable their timers:

      ```bash
      UNIT_PATH="$HOME/.local/bin:$HOME/.opencode/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
      UNIT_UID="$(id -u)"
      for stem in oc-allocator-loop oc-standing-recover oc-check-in oc-allocator-check-in oc-boom oc-engine-retention oc-wfsize; do
        for ext in service timer; do
          sed -e "s|@USER@|$USER|g" -e "s|@HOME@|$HOME|g" -e "s|@UID@|$UNIT_UID|g" \
              -e "s|@REPO@|$C|g" -e "s|@OC_SH@|$C/scripts/oc.sh|g" -e "s|@PATH@|$UNIT_PATH|g" \
              "$C/scripts/systemd/${stem}.${ext}" | sudo -n tee "/etc/systemd/system/${stem}.${ext}" >/dev/null
          sudo -n chmod 0644 "/etc/systemd/system/${stem}.${ext}"
        done
      done
      sudo -n systemctl daemon-reload
      sudo -n systemctl enable --now oc-allocator-loop.timer oc-standing-recover.timer \
        oc-check-in.timer oc-allocator-check-in.timer oc-boom.timer \
        oc-engine-retention.timer oc-wfsize.timer
      ```

    On a release that changes the engine's schema floors
    (`min_writer_version`/`min_reader_version`, both `DEFAULT 0`), activate in
    this order: Manager App (`bash transcription-pane/start.sh restart`, which
    serves V1 and V2 in-process inside `oc-manager-app.service` and verifies
    readiness via `pane_quiet.py`) → `oc engine install` →
    `oc engine restart --json` then `oc engine status --json` → Claude/Neon host
    warm restart. Each older process keeps working until its turn: additive
    steps never lock it out, while a breaking floor fails closed (CLI exit `75`,
    App HTTP `503`, keeper exit `75` and no restart loop) instead of writing
    through a stale build.

    **Check:** `oc backup units`, `oc history status`,
    `oc archive_daily --status`, `oc engine status`, `oc export status`,
    `oc mem timers --status`, `oc vitals --status`, `systemctl list-timers --all`
    and `systemctl is-active oc-phone-links.service`. On a fresh install, a
    registered timer can be healthy before its first run; check the run result
    once due (`oc backup status` for the backup).
    These backups end on E:. A copy off this machine (another disk, the cloud)
    is not part of this system and not an install step: it is recommended, set
    up with your own tools, pointed at the Manager Library ([ap:SDSOWU]).

12. **WSL · per-session memory cap and its watcher.** Run `oc memory_cap --install`
    and check `oc memory_cap --status`: the watcher should be active and the
    shared high, maximum and swap values should read 160, 192 and 24 GiB.
    Follow [Memory cap → One-time installation](command-memory-cap.md#one-time-installation)
    for OpenCode activation and the Claude launch boundary. The system OOM
    setting in step 2 is separate; it is not the per-session cap.

13. **Both · sentinel tripwire.** See [Tripwire → What runs where](tripwire.md#what-runs-where)
    and [Commands](tripwire.md#commands).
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
    seats before the next sign-in. It starts `oc-engine.service`,
    `oc-manager-app.service`, `oc-payload-proxy.service`, OpenCode's native
    service, the Claude host, the Windows Workflowy daemon, and
    `oc-standing-recover.service`; it is not an installer or a primary Manager
    launch.
    Keep the real Workflowy tab connected, open the App, and use **+ New
    Manager** or resume your existing primary. The Manager Sessions and
    Program Conductor Toolkit are Workflowy outlines: use your existing
    authorized copy, not another local install. **Check:** `oc managers`,
     then the manual quick check in [ap:813C0E]. For the optional project-specific
    local commit hook, see your repository's hook setup. For the optional
    private dashboard tunnel on Windows, run
    `.\scripts\windows\mealplan_tunnel.ps1 -Install` (optional local tunnel).
