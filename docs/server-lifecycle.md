# OpenCode server lifecycle (WSL)

Run from PowerShell; the command stays in the foreground to report progress,
while Python detaches **only** the server with `start_new_session=True` and
redirected stdin/stdout/stderr. It then returns. Closing PowerShell after
readiness does not terminate the server. No external `setsid`, `&` or sleep is
needed. The old required-45-second-sleep explanation was not established.

```powershell
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"
```

The script:
1. Requires the configured broker destination to be reachable. In Dan's current
   configuration this is the **Windows-hosted broker**; start Windows MCP first.
   This is not a bidirectional automatic broker failover setup.
2. Refuses a restart if OpenCode reports busy/retrying sessions.
3. Stops the identified existing server and verifies exit/port release.
4. Syncs `agents/AGENTS.md` **before** launch.
5. Starts exactly one server and checks `/global/health`.
6. Calls `/mcp` explicitly to initialize and verify MCP servers. In v1.18.30,
   a successful `/session` response did not by itself start Workflowy MCP.
7. Prints readiness and the attach command. Logs: `/tmp/opencode-serve.log`.

```powershell
wsl bash -lc "opencode attach http://127.0.0.1:4096"
wsl bash -lc "ss -ltnp 'sport = :4096'"
```

MCP status is not tab-registry proof: use Workflowy's `system.broker.status` for
that. Do not use bare `grep 4096` on `ss`; it also matches the backlog column.

Cache reset is separate and lives in `workflowy-nexus-mcp-tools/scripts/`.
Stop all Windows hosts/broker manually, perform the WSL reset, clear Windows
cache, restart Windows MCP/broker first, then run this launcher.

Test real detached-child lifetime and pipe closure without starting OpenCode:

```sh
python3 scripts/test_opencode_server.py -v
```
