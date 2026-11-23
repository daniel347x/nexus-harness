# The agent ecosystem's start at Windows sign-in: a per-user logon task that runs start_after_reboot.sh in WSL,
# so a reboot needs no hands. Pattern: mealplan_tunnel.ps1. Run from PowerShell, not as administrator:
#   -Install [-Disabled]   register (or re-register) the task; -Disabled registers it switched off
#   -Enable | -Disable     switch it on or off
#   -Status                its state, last run and result, and the tail of its log
#   -Uninstall             remove the task
#   -Run                   what the task itself runs: start_after_reboot.sh in WSL, appended to the log
# Log (WSL): ~/.local/state/opencode-companion/start-after-reboot.log
param([switch]$Install, [switch]$Disabled, [switch]$Enable, [switch]$Disable, [switch]$Status,
      [switch]$Uninstall, [switch]$Run, [string]$Distro = 'Ubuntu')
$ErrorActionPreference = 'Stop'
$taskName = 'agent-ecosystem-start-after-reboot'
$script = '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/start_after_reboot.sh'
$logDir = '$HOME/.local/state/opencode-companion'
$log = $logDir + '/start-after-reboot.log'

if ($Run) {
    # One argv for bash (no embedded double quotes: Windows PowerShell 5.1 does not escape them for native commands).
    $cmd = 'mkdir -p ' + $logDir + '; { echo; echo == $(date -Is) logon task ==; bash ' + $script + '; } >> ' + $log + ' 2>&1'
    & wsl.exe -d $Distro -e bash -lc $cmd
    exit $LASTEXITCODE
}

if ($Install) {
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $action = New-ScheduledTaskAction -Execute $powershell -Argument (
        "-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Run -Distro $Distro")
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $trigger.Delay = 'PT1M'  # let the network and Tailscale come up first
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Force -Description (
        'At sign-in, runs start_after_reboot.sh in WSL (Workflowy daemon, proxy, OpenCode, Manager App, Claude host, ' +
        'standing agents). Log: ~/.local/state/opencode-companion/start-after-reboot.log') | Out-Null
    if ($Disabled) { Disable-ScheduledTask -TaskName $taskName | Out-Null }
    $Status = $true
}
if ($Enable)    { Enable-ScheduledTask -TaskName $taskName | Out-Null; $Status = $true }
if ($Disable)   { Disable-ScheduledTask -TaskName $taskName | Out-Null; $Status = $true }
if ($Uninstall) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false; "Removed $taskName"; exit 0 }

if ($Status) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $task) { "$taskName : not registered (run with -Install)"; exit 1 }
    $info = Get-ScheduledTaskInfo -TaskName $taskName
    "$taskName : $($task.State) - last run $($info.LastRunTime) - last result $($info.LastTaskResult)"
    & wsl.exe -d $Distro -e bash -lc ('tail -n 15 ' + $log + ' 2>/dev/null || echo no log yet')
    exit 0
}
'Usage: start_after_reboot_task.ps1 -Install [-Disabled] | -Enable | -Disable | -Status | -Uninstall | -Run'
