# The WSL backup's watchdog (plan [ap:UT4IK9], MasterSpec section 5.11): an hourly per-user task that shows a Windows
# notification from the backup's ONE health truth, E:\WSL-Backup\receipts\health.json, read directly and judged live:
#   (a) E:\WSL-Backup\.oc-backup-root.json is missing (is E: there?);
#   (b) health.json is missing, unreadable or structurally incomplete (no readable published_at or
#       tiers.15m.last_good_at), was published over 60 minutes ago (unless an active long run within its limit
#       explains the delay), or the 15m tier's last_good_at is over 45 minutes old while no 15m run is in progress and
#       no long run within its limit explains it -- every age is computed live from the UTC timestamps, never from a
#       stored age_minutes, so a fresh hourly copy can never hide a dead 15-minute snapshot;
#   (c) health.json.state is "red" (its problems are reported);
#   (d) WSL itself is not running.
# degraded and a non-zero unaccounted_count NEVER notify: those are the census's and the Manager App's to read, not a
# Windows toast. It is the one check that still works when WSL itself is gone or its timers have vanished. Pattern:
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

function Convert-Utc($value) {
    # Every stored timestamp is UTC ISO-8601: parse it as UTC, and never trust a stored age in its place.
    if ($null -eq $value -or "$value".Trim() -eq '') { return $null }
    if ($value -is [datetime]) { return $value.ToUniversalTime() }
    try {
        return [datetime]::Parse([string]$value, [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal')
    } catch { return $null }
}

function Get-Problems {
    $problems = @()
    $receipts = Join-Path $Root 'receipts'
    if (-not (Test-Path -LiteralPath (Join-Path $Root '.oc-backup-root.json'))) {
        $problems += "$Root has no backup marker: is E: there?"
    }
    # A long run (hourly, 6-hour, daily, Library, verify) holds the lock for minutes and displaces 15-minute runs:
    # inside its limit (config busy_fail_minutes) the backup is busy, not stale. A 15m run is never in this table:
    # a 15m run stuck over its own limit explains nothing and must not mask 15m staleness.
    $busy = $false
    $limits = @{ '1h' = 40; '6h' = 120; 'daily' = 60; 'library' = 180; 'verify' = 90 }
    $current = Join-Path $receipts 'current-run.json'
    if (Test-Path -LiteralPath $current) {
        try {
            $run = Get-Content -LiteralPath $current -Raw | ConvertFrom-Json
            $tier = [string]$run.tier
            $since = Convert-Utc $run.started_at
            if ($run.state -eq 'running' -and $limits.ContainsKey($tier) -and $null -ne $since) {
                $held = [int]([datetime]::UtcNow - $since).TotalMinutes
                if ($held -le $limits[$tier]) { $busy = $true }
                else { $problems += "a $tier run has been running for $held minutes (limit $($limits[$tier]) minutes)" }
            }
        } catch { }   # an unreadable current-run file is no evidence of an active run
    }
    # ONE atomic truth, read directly: receipts\health.json.
    $healthPath = Join-Path $receipts 'health.json'
    $health = $null
    if (-not (Test-Path -LiteralPath $healthPath)) {
        $problems += 'no receipts\health.json: the backup has never published its health'
    } else {
        $why = $null
        try { $health = Get-Content -LiteralPath $healthPath -Raw | ConvertFrom-Json }
        catch { $why = $_.Exception.Message }
        if ($null -eq $health) {
            $problems += "receipts\health.json is unreadable or empty$(if ($why) { ': ' + $why })"
        }
    }
    if ($null -ne $health) {
        $published = Convert-Utc $health.published_at
        if ($null -eq $published) {
            $problems += 'receipts\health.json is incomplete: no readable published_at'
        } elseif (([datetime]::UtcNow - $published).TotalMinutes -gt 60 -and -not $busy) {
            $age = [int]([datetime]::UtcNow - $published).TotalMinutes
            $problems += "the backup's health was published $age minutes ago (limit 60 minutes)"
        }
        $tier15 = $null
        if ($null -ne $health.tiers) { $tier15 = $health.tiers.'15m' }
        $good15 = $null
        if ($null -ne $tier15) { $good15 = Convert-Utc $tier15.last_good_at }
        if ($null -eq $good15) {
            $problems += 'receipts\health.json is incomplete: no readable tiers.15m.last_good_at'
        } elseif (([datetime]::UtcNow - $good15).TotalMinutes -gt $StaleMinutes -and
                  $null -eq $tier15.in_progress -and -not $busy) {
            $age = [int]([datetime]::UtcNow - $good15).TotalMinutes
            $problems += "the newest 15-minute snapshot is $age minutes old (limit $StaleMinutes minutes)"
        }
        if ($health.state -eq 'red') {
            $reported = @($health.problems | Where-Object { $null -ne $_ -and "$_".Trim() -ne '' })
            if ($reported.Count) { foreach ($entry in $reported) { $problems += "$entry" } }
            else { $problems += 'receipts\health.json reports state red: oc.sh backup status' }
        }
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
        'Hourly: a Windows notification when the WSL backup in E:\WSL-Backup reports red, its health.json is missing, ' +
        'unreadable, stale or incomplete, its newest 15-minute snapshot is over 45 minutes old without a long run ' +
        'explaining it, or WSL is not running (opencode-companion scripts/windows/wsl_backup_watchdog.ps1).') | Out-Null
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
