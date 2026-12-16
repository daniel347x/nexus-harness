# The WSL backup's watchdog (U8-P9 / N-10 / F-7 [ap:53D8V2]): an hourly per-user Windows task that alarms strictly
# on recorded facts — ZERO wall-clock staleness comparisons, ZERO side-file run state reads, ZERO empty catch blocks:
#   (a) E:\WSL-Backup\.oc-backup-root.json is missing (is E: there?);
#   (b) E:\WSL-Backup\receipts\health.json is missing, unreadable, non-object, or reports state "red";
#   (c) WSL distribution is not running (wsl.exe errors are captured honestly as "not known", never "not running");
#   (d) any of the six wsl-backup-*.service units reports a systemd Result other than "success" (including unknown/empty);
#   (e) oc.sh backup status --json reports any passed backup-due ring (displayed beside last_good_at, display only).
# degraded and a non-zero unaccounted_count NEVER notify. Errors during notification or writing watchdog-last.json
# are logged to watchdog.log and stderr and exit non-zero so Task Scheduler records LastTaskResult for
# job:oc-windows-watch.
#
# Run from PowerShell, not as administrator (from WSL:
# powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\...\scripts\windows\wsl_backup_watchdog.ps1' -Install):
#   -Install         register (or re-register) the hourly task; runs hidden (conhost --headless)
#   -Status          its state, last run and result, and the last check it wrote
#   -Uninstall       remove the task
#   -Run [-DryRun]   what the task runs: check, print the verdict, and notify on a problem unless -DryRun
#   -Test            show one test notification, to see that the alarm can reach you
# Each check is written to E:\WSL-Backup\receipts\watchdog-last.json (one small file, replaced each hour).
param(
    [switch]$Install,
    [switch]$Status,
    [switch]$Uninstall,
    [switch]$Run,
    [switch]$DryRun,
    [switch]$Test,
    [string]$Root = 'E:\WSL-Backup',
    [string]$Distro = 'Ubuntu',
    [string]$WslUser = 'daniel347x',
    [string]$OcShPath = '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh',
    [string]$WslExe = 'wsl.exe'
)
$ErrorActionPreference = 'Stop'
$taskName = 'wsl-backup-watchdog'
$backupUnits = @(
    'wsl-backup-15m.service',
    'wsl-backup-1h.service',
    'wsl-backup-6h.service',
    'wsl-backup-daily.service',
    'wsl-backup-library.service',
    'wsl-backup-weekly.service'
)

function Write-WatchdogLog([string]$Message) {
    $stamp = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    $line = "$stamp $Message"
    [Console]::Error.WriteLine($line)
    $receipts = Join-Path $Root 'receipts'
    if (Test-Path -LiteralPath $receipts) {
        [IO.File]::AppendAllText(
            (Join-Path $receipts 'watchdog.log'),
            ($line + "`n"),
            (New-Object Text.UTF8Encoding $false)
        )
    }
}

function Invoke-WslCommand([string[]]$Arguments) {
    $env:WSL_UTF8 = '1'
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $exitCode = 1
    $errText = $null
    $outText = ''
    try {
        $raw = & $WslExe @Arguments 2>&1
        $exitCode = if ($null -ne $LASTEXITCODE) { [int]$LASTEXITCODE } else { 0 }
        $outText = (($raw | ForEach-Object { "$_" }) -join "`n") -replace "`0", ''
    } catch {
        $errText = $_.Exception.Message
        $exitCode = 1
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return [pscustomobject]@{
        ExitCode = $exitCode
        Output   = $outText.Trim()
        Error    = $errText
    }
}

function Get-LastGoodDisplay($statusDoc, [string]$key, $ring) {
    if ($null -ne $ring -and $null -ne $ring.PSObject.Properties['last_good_at'] -and
        $null -ne $ring.last_good_at -and "$($ring.last_good_at)".Trim() -ne '') {
        return [string]$ring.last_good_at
    }
    if ($null -ne $statusDoc.PSObject.Properties['tiers'] -and $null -ne $statusDoc.tiers) {
        $tierProp = $statusDoc.tiers.PSObject.Properties[$key]
        if ($null -ne $tierProp -and $null -ne $tierProp.Value -and
            $null -ne $tierProp.Value.PSObject.Properties['last_good_at'] -and
            $null -ne $tierProp.Value.last_good_at -and "$($tierProp.Value.last_good_at)".Trim() -ne '') {
            return [string]$tierProp.Value.last_good_at
        }
    }
    if ($key -eq 'verify' -and $null -ne $statusDoc.PSObject.Properties['verify'] -and $null -ne $statusDoc.verify) {
        if ($null -ne $statusDoc.verify.PSObject.Properties['last_ok'] -and $null -ne $statusDoc.verify.last_ok) {
            foreach ($cand in @('last_good_at', 'finished_at')) {
                $p = $statusDoc.verify.last_ok.PSObject.Properties[$cand]
                if ($null -ne $p -and $null -ne $p.Value -and "$($p.Value)".Trim() -ne '') {
                    return [string]$p.Value
                }
            }
        }
        foreach ($cand in @('last_good_at', 'finished_at')) {
            $p = $statusDoc.verify.PSObject.Properties[$cand]
            if ($null -ne $p -and $null -ne $p.Value -and "$($p.Value)".Trim() -ne '') {
                return [string]$p.Value
            }
        }
    }
    if ($key -eq 'k-second' -and $null -ne $statusDoc.PSObject.Properties['git_second_disk'] -and $null -ne $statusDoc.git_second_disk) {
        foreach ($cand in @('last_good_at', 'finished_at')) {
            $p = $statusDoc.git_second_disk.PSObject.Properties[$cand]
            if ($null -ne $p -and $null -ne $p.Value -and "$($p.Value)".Trim() -ne '') {
                return [string]$p.Value
            }
        }
    }
    if ($key.StartsWith('library-') -and $null -ne $statusDoc.PSObject.Properties['library'] -and $null -ne $statusDoc.library) {
        if ($key.StartsWith('library-weekly-') -and $null -ne $statusDoc.library.PSObject.Properties['weekly'] -and $null -ne $statusDoc.library.weekly) {
            $wLabel = $key.Substring('library-weekly-'.Length)
            $wProp = $statusDoc.library.weekly.PSObject.Properties[$wLabel]
            if ($null -ne $wProp -and $null -ne $wProp.Value) {
                foreach ($cand in @('last_good_at', 'finished_at')) {
                    $p = $wProp.Value.PSObject.Properties[$cand]
                    if ($null -ne $p -and $null -ne $p.Value -and "$($p.Value)".Trim() -ne '') {
                        return [string]$p.Value
                    }
                }
            }
        }
        $subKey = $key.Substring('library-'.Length)
        $subProp = $statusDoc.library.PSObject.Properties[$subKey]
        if ($null -ne $subProp -and $null -ne $subProp.Value) {
            foreach ($cand in @('last_good_at', 'finished_at')) {
                $p = $subProp.Value.PSObject.Properties[$cand]
                if ($null -ne $p -and $null -ne $p.Value -and "$($p.Value)".Trim() -ne '') {
                    return [string]$p.Value
                }
            }
        }
    }
    return 'not recorded'
}

function Get-Problems {
    $problems = @()
    $receipts = Join-Path $Root 'receipts'
    if (-not (Test-Path -LiteralPath (Join-Path $Root '.oc-backup-root.json'))) {
        $problems += "$Root has no backup marker: is E: there?"
    }

    # 1. Backup health verdict on E:\WSL-Backup (red only on recorded facts; ZERO clock comparisons).
    $healthPath = Join-Path $receipts 'health.json'
    $health = $null
    if (-not (Test-Path -LiteralPath $healthPath)) {
        $problems += 'no receipts\health.json: the backup has never published its health'
    } else {
        $why = $null
        try { $health = Get-Content -LiteralPath $healthPath -Raw | ConvertFrom-Json }
        catch { $why = $_.Exception.Message }
        if ($null -eq $health -or ($health -isnot [pscustomobject])) {
            $problems += "receipts\health.json is unreadable or not a JSON object$(if ($why) { ': ' + $why })"
            $health = $null
        }
    }
    if ($null -ne $health) {
        if ($health.state -eq 'red') {
            $reported = @($health.problems | Where-Object { $null -ne $_ -and "$_".Trim() -ne '' })
            if ($reported.Count) {
                foreach ($entry in $reported) { $problems += "$entry" }
            } else {
                $problems += 'receipts\health.json reports state red: oc.sh backup status'
            }
        }
    }

    # 2. Windows' own answer whether the WSL distribution runs (wsl.exe errors -> not known, never "not running").
    $wslCheck = Invoke-WslCommand @('--list', '--running', '--quiet')
    $wslRunning = $false
    if ($null -ne $wslCheck.Error -or $wslCheck.ExitCode -ne 0) {
        $detail = if ($wslCheck.Error) { $wslCheck.Error } elseif ($wslCheck.Output) { $wslCheck.Output } else { "exit $($wslCheck.ExitCode)" }
        $problems += "WSL ($Distro) status not known ($detail)"
    } elseif ($wslCheck.Output -notmatch "(?m)^\s*$([regex]::Escape($Distro))\s*$") {
        $problems += "WSL ($Distro) is not running"
    } else {
        $wslRunning = $true
    }

    if ($wslRunning) {
        # 3. Each wsl-backup-* systemd unit's recorded Result, ActiveState, and ExecMainExitTimestamp.
        foreach ($unit in $backupUnits) {
            $show = Invoke-WslCommand @(
                '-d', $Distro, '-u', 'root',
                'systemctl', 'show', $unit,
                '-p', 'Result', '-p', 'ActiveState', '-p', 'ExecMainExitTimestamp'
            )
            if ($null -ne $show.Error -or $show.ExitCode -ne 0) {
                $detail = if ($show.Error) { $show.Error } elseif ($show.Output) { $show.Output } else { "exit $($show.ExitCode)" }
                $problems += "$unit status not known ($detail)"
                continue
            }
            $fields = @{}
            foreach ($line in ($show.Output -split "`r?`n")) {
                if ($line -match '^([A-Za-z0-9_]+)=(.*)$') {
                    $fields[$matches[1]] = $matches[2].Trim()
                }
            }
            $resVal = if ($fields.ContainsKey('Result')) { $fields['Result'] } else { '' }
            $activeVal = if ($fields.ContainsKey('ActiveState')) { $fields['ActiveState'] } else { '' }
            $exitTs = if ($fields.ContainsKey('ExecMainExitTimestamp')) { $fields['ExecMainExitTimestamp'] } else { '' }
            if ($resVal -eq '' -or $resVal -eq 'unknown') {
                $problems += "$unit Result is not known (ActiveState=$activeVal, ExecMainExitTimestamp=$exitTs)"
            } elseif ($resVal -ne 'success') {
                $problems += "$unit recorded Result=$resVal (ActiveState=$activeVal, ExecMainExitTimestamp=$exitTs)"
            }
        }

        # 4. Each configured backup-due ring read through Room via oc.sh backup status --json (no clock comparison).
        $statusCall = Invoke-WslCommand @(
            '-d', $Distro, '-u', $WslUser,
            'bash', $OcShPath, 'backup', 'status', '--json'
        )
        $statusDoc = $null
        $statusParseErr = $null
        if ($null -ne $statusCall.Error) {
            $statusParseErr = $statusCall.Error
        } elseif ($statusCall.Output -eq '') {
            $statusParseErr = "empty output (exit $($statusCall.ExitCode))"
        } else {
            try { $statusDoc = $statusCall.Output | ConvertFrom-Json }
            catch { $statusParseErr = "$($_.Exception.Message) (exit $($statusCall.ExitCode))" }
        }
        if ($null -ne $statusParseErr -or $null -eq $statusDoc -or ($statusDoc -isnot [pscustomobject])) {
            $detail = if ($statusParseErr) { $statusParseErr } else { 'output is not a JSON object' }
            $problems += "backup status due rings not known ($detail)"
        } else {
            $dueProp = $statusDoc.PSObject.Properties['due']
            if ($null -eq $dueProp -or $null -eq $dueProp.Value -or ($dueProp.Value -isnot [pscustomobject])) {
                $problems += 'backup status due rings not known (missing due section)'
            } else {
                foreach ($entry in $dueProp.Value.PSObject.Properties) {
                    $key = $entry.Name
                    $ring = $entry.Value
                    if ($null -eq $ring) { continue }
                    $msg = if ($null -ne $ring.PSObject.Properties['message'] -and $null -ne $ring.message) { $ring.message } else { $ring }
                    $stateVal = if ($null -ne $msg.PSObject.Properties['state']) { [string]$msg.state } else { '' }
                    $passedAt = if ($null -ne $msg.PSObject.Properties['passed_at']) { $msg.passed_at } else { $null }
                    $isPassed = ($stateVal -eq 'passed') -or ($null -ne $passedAt -and "$passedAt".Trim() -ne '')
                    if ($isPassed) {
                        $t0 = 'not recorded'
                        foreach ($cand in @('renewed_at', 'since', 'sent_at')) {
                            if ($null -ne $ring.PSObject.Properties[$cand] -and $null -ne $ring.$cand -and "$($ring.$cand)".Trim() -ne '') {
                                $t0 = [string]$ring.$cand; break
                            }
                            if ($null -ne $msg.PSObject.Properties[$cand] -and $null -ne $msg.$cand -and "$($msg.$cand)".Trim() -ne '') {
                                $t0 = [string]$msg.$cand; break
                            }
                        }
                        $dueAt = 'not recorded'
                        foreach ($cand in @('due_at', 'wake')) {
                            if ($null -ne $ring.PSObject.Properties[$cand] -and $null -ne $ring.$cand -and "$($ring.$cand)".Trim() -ne '') {
                                $dueAt = [string]$ring.$cand; break
                            }
                            if ($null -ne $msg.PSObject.Properties[$cand] -and $null -ne $msg.$cand -and "$($msg.$cand)".Trim() -ne '') {
                                $dueAt = [string]$msg.$cand; break
                            }
                        }
                        $lastGood = Get-LastGoodDisplay $statusDoc $key $ring
                        $problems += "no renewal of the $key backup deadline recorded since $t0; it fell due at $dueAt (last_good_at: $lastGood)"
                    }
                }
            }
        }
    }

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
    Show-Notification 'WSL backup watchdog' 'A test: when the backup reports red, a unit fails, a backup-due ring passes, or WSL is down, the hourly check shows a notice like this.'
    'test notification shown'
    exit 0
}

if ($Run) {
    $runtimeError = $false
    $problems = Get-Problems
    $verdict = if ($problems.Count) { 'PROBLEM' } else { 'ok' }
    $notified = $false
    $notifyError = $null
    if ($problems.Count -and -not $DryRun) {
        try {
            Show-Notification 'WSL backup needs attention' ($problems -join ' · ')
            $notified = $true
        } catch {
            $notifyError = $_.Exception.Message
            $runtimeError = $true
            Write-WatchdogLog "toast notification failed: $notifyError"
        }
    }
    $record = [ordered]@{
        checked_at   = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        verdict      = $verdict
        problems     = $problems
        notified     = $notified
        notify_error = $notifyError
        dry_run      = [bool]$DryRun
    }
    try {
        $receipts = Join-Path $Root 'receipts'
        if (-not (Test-Path -LiteralPath $receipts)) {
            throw "receipts directory missing: $receipts"
        }
        # UTF-8 without a byte-order mark, so any JSON reader takes it.
        [IO.File]::WriteAllText(
            (Join-Path $receipts 'watchdog-last.json'),
            ($record | ConvertTo-Json -Depth 6),
            (New-Object Text.UTF8Encoding $false)
        )
    } catch {
        $writeErr = $_.Exception.Message
        $runtimeError = $true
        Write-WatchdogLog "failed writing watchdog-last.json: $writeErr"
    }
    "$verdict$(if ($problems.Count) { ': ' + ($problems -join ' · ') })"
    if ($runtimeError) { exit 1 }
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
    # Hung-run per-run limit: 3600 s (PT1H), approved directly by Dan [ap:53D8V2] (F-7, 2026-12-14 19:39 EST,
    # settling DR-20261214-199 / M-6810; 1-hour floor beside [ap:ERSQ0A] because Windows Task Scheduler's
    # Operational log is disabled on this host, read 2026-12-14, so no per-run history is recorded).
    $settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 3600) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Force -Description (
        'Hourly: a Windows notification when the WSL backup in E:\WSL-Backup reports red, health.json is missing or ' +
        'unreadable, WSL is not running, a wsl-backup-* systemd unit Result is not success, or a backup-due ring has ' +
        'passed (opencode-companion scripts/windows/wsl_backup_watchdog.ps1).') | Out-Null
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
