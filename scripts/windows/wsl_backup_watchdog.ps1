# The WSL backup's watchdog (plan [ap:UT4IK9] §5.2): an hourly per-user task that shows a Windows notification when
# the newest good snapshot in E:\WSL-Backup is over 45 minutes old, an alarm is latched, or WSL is not running. It is
# the one check that still works when WSL itself is gone or its timers have vanished. Pattern:
# start_after_reboot_task.ps1. Run from PowerShell, not as administrator (from WSL:
# powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\...\scripts\windows\wsl_backup_watchdog.ps1' -Install):
#   -Install         register (or re-register) the hourly task; it runs hidden (conhost --headless), never a window
#   -Status          its state, last run and result, and the last check it wrote
#   -Uninstall       remove the task
#   -Run [-DryRun]   what the task runs: check, print the verdict, and notify on a problem unless -DryRun
#   -Test            show one test notification, to see that the alarm can reach you
# Each check is written to E:\WSL-Backup\receipts\watchdog-last.json (one small file, replaced each hour).
param([switch]$Install, [switch]$Status, [switch]$Uninstall, [switch]$Run, [switch]$DryRun, [switch]$Test,
      [string]$Root = 'E:\WSL-Backup', [int]$StaleMinutes = 45, [string]$Distro = 'Ubuntu')
$ErrorActionPreference = 'Stop'
$taskName = 'wsl-backup-watchdog'

function Get-Problems {
    $problems = @()
    $receipts = Join-Path $Root 'receipts'
    if (-not (Test-Path -LiteralPath (Join-Path $Root '.oc-backup-root.json'))) {
        $problems += "$Root has no backup marker: is E: there?"
    }
    $success = Join-Path $receipts 'last-success.json'
    if (Test-Path -LiteralPath $success) {
        try {
            $data = Get-Content -LiteralPath $success -Raw | ConvertFrom-Json
            $value = $data.finished_at
            if ($value -is [datetime]) { $finished = $value.ToUniversalTime() }
            else {
                $finished = [datetime]::Parse([string]$value, [Globalization.CultureInfo]::InvariantCulture,
                    [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal')
            }
            $age = [int]([datetime]::UtcNow - $finished).TotalMinutes
            # A long run (hourly, 6-hour, daily, Library, verify) holds the lock for minutes and displaces 15-minute
            # runs: inside its limit (config busy_fail_minutes) the backup is busy, not stale.
            $busy = $false
            $current = Join-Path $receipts 'current-run.json'
            if (Test-Path -LiteralPath $current) {
                $run = Get-Content -LiteralPath $current -Raw | ConvertFrom-Json
                $limits = @{ '1h' = 40; '6h' = 120; 'daily' = 60; 'library' = 180; 'verify' = 90 }
                if ($run.state -eq 'running' -and $limits.ContainsKey([string]$run.tier)) {
                    $since = $run.started_at
                    if ($since -isnot [datetime]) {
                        $since = [datetime]::Parse([string]$since, [Globalization.CultureInfo]::InvariantCulture,
                            [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal')
                    } else { $since = $since.ToUniversalTime() }
                    $held = [int]([datetime]::UtcNow - $since).TotalMinutes
                    if ($held -le $limits[[string]$run.tier]) { $busy = $true }
                    else { $problems += "a $($run.tier) run has been running for $held minutes" }
                }
            }
            if ($age -gt $StaleMinutes -and -not $busy) {
                $problems += "the newest good snapshot is $age minutes old ($($data.snapshot))"
            }
        } catch { $problems += "last-success.json is unreadable: $($_.Exception.Message)" }
    } else { $problems += 'no good snapshot has ever been recorded' }
    if (Test-Path -LiteralPath (Join-Path $receipts 'ALARM.json')) {
        $problems += 'an alarm is latched (a source shrank or vanished); thinning is stopped: oc.sh backup status'
    }
    $env:WSL_UTF8 = '1'
    $running = ((& wsl.exe --list --running --quiet 2>$null) -join "`n") -replace "`0", ''
    if ($running -notmatch "(?m)^\s*$([regex]::Escape($Distro))\s*$") { $problems += "WSL ($Distro) is not running" }
    return ,$problems
}

function Show-Notification([string]$title, [string]$body) {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $esc = { param($s) [Security.SecurityElement]::Escape($s) }
    $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$(& $esc $title)</text>" +
                 "<text>$(& $esc $body)</text></binding></visual></toast>")
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
}

if ($Test) {
    Show-Notification 'WSL backup watchdog' 'A test: when the backup stops or WSL is down, the hourly check shows a notice like this.'
    'test notification shown'
    exit 0
}

if ($Run) {
    $problems = Get-Problems
    $verdict = if ($problems.Count) { 'PROBLEM' } else { 'ok' }
    $notified = $false
    $notifyError = $null
    if ($problems.Count -and -not $DryRun) {
        try { Show-Notification 'WSL backup needs attention' ($problems -join ' · '); $notified = $true }
        catch { $notifyError = $_.Exception.Message }
    }
    $record = [ordered]@{ checked_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'); verdict = $verdict;
                          problems = $problems; notified = $notified; notify_error = $notifyError; dry_run = [bool]$DryRun }
    try {
        $receipts = Join-Path $Root 'receipts'
        if (Test-Path -LiteralPath $receipts) {  # UTF-8 without a byte-order mark, so any JSON reader takes it
            [IO.File]::WriteAllText((Join-Path $receipts 'watchdog-last.json'), ($record | ConvertTo-Json),
                                    (New-Object Text.UTF8Encoding $false))
        }
    } catch { }
    "$verdict$(if ($problems.Count) { ': ' + ($problems -join ' · ') })"
    exit 0
}

if ($Install) {
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
    $action = New-ScheduledTaskAction -Execute $conhost -Argument (
        "--headless `"$powershell`" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Run")
    $first = (Get-Date).Date.AddHours((Get-Date).Hour + 1).AddMinutes(7)
    $trigger = New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Hours 1)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Force -Description (
        'Hourly: a Windows notification when the WSL backup in E:\WSL-Backup is over 45 minutes stale, an alarm is ' +
        'latched, or WSL is not running (opencode-companion scripts/windows/wsl_backup_watchdog.ps1).') | Out-Null
    $Status = $true
}
if ($Uninstall) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false; "Removed $taskName"; exit 0 }

if ($Status) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $task) { "$taskName : not registered (run with -Install)"; exit 1 }
    $info = Get-ScheduledTaskInfo -TaskName $taskName
    "$taskName : $($task.State) - next run $($info.NextRunTime) - last run $($info.LastRunTime) - last result $($info.LastTaskResult)"
    "repeats every $($task.Triggers[0].Repetition.Interval) for '$($task.Triggers[0].Repetition.Duration)' (empty = indefinitely)"
    $last = Join-Path $Root 'receipts\watchdog-last.json'
    if (Test-Path -LiteralPath $last) { Get-Content -LiteralPath $last -Raw } else { 'no check written yet' }
    exit 0
}
'Usage: wsl_backup_watchdog.ps1 -Install | -Status | -Uninstall | -Run [-DryRun] | -Test'
