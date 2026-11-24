# oc_tripwire_watch.ps1 - the sentinel tripwire's Windows side (opencode-companion; docs/tripwire.md).
# WSL sees no file events on /mnt/e (9p drvfs), but Windows does: a FileSystemWatcher here sees a delete or move of an
# E: sentinel whether it came from WSL or from Windows (Explorer, the Recycle Bin), and trips the WSL halt through
# `oc_tripwire.py trip` (the watcher's inbox door). If WSL cannot be reached, it shows its own pop-up and logs why.
# Deployed by `oc.sh tripwire install` to C:\ProgramData\oc-tripwire\ with config.json (written there from
# /etc/oc-tripwire/sentinels.toml), and run at sign-in by the scheduled task oc-tripwire-e (conhost --headless).
#   -Run [-Config PATH] [-ExitAfterSeconds N]   the watcher itself (the drill runs one on its own config)
#   -Install | -Uninstall | -Status             the per-user logon task (Run from PowerShell, not as administrator)
param([switch]$Run, [switch]$Install, [switch]$Uninstall, [switch]$Status, [string]$Config = '',
      [int]$ExitAfterSeconds = 0)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $PSCommandPath
if (-not $Config) { $Config = Join-Path $here 'config.json' }
$taskName = 'oc-tripwire-e'

function Read-Config { Get-Content -Raw -LiteralPath $Config | ConvertFrom-Json }

function Write-Log($cfg, [string]$line) {
    try {
        if ((Test-Path -LiteralPath $cfg.log) -and (Get-Item -LiteralPath $cfg.log).Length -gt 262144) {
            Move-Item -LiteralPath $cfg.log -Destination ($cfg.log + '.1') -Force
        }
        Add-Content -LiteralPath $cfg.log -Value ((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ') + ' ' + $line)
    } catch { }
}

function To-Wsl([string]$p) { '/mnt/' + $p.Substring(0, 1).ToLower() + ($p.Substring(2) -replace '\\', '/') }

# wsl.exe reads its own options unquoted (a quoted "-d" is not an option): quote only what needs it
function Quote([string]$s) { if ($s -eq '' -or $s -match '[\s"]') { '"' + ($s -replace '"', '\"') + '"' } else { $s } }

function Show-Popup([string]$title, [string]$text) {
    $t = $text.Replace("'", "''"); $tt = $title.Replace("'", "''")
    $ps = "[void](New-Object -ComObject WScript.Shell).Popup('$t', 0, '$tt', 0x1000 + 0x30)"
    Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -WindowStyle Hidden `
        -ArgumentList @('-NoProfile', '-Command', $ps) | Out-Null
}

# @beacon[
#   id=oc-tripwire@Invoke-Trip,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Forwards one E: event to the WSL halt: runs the config's trip_command (wsl.exe ... oc_tripwire.py trip --path P --reason R --source windows) and waits up to 30 s; WSL not reached or a non-zero exit shows a Windows pop-up of its own and logs why. Mode off logs only.,
# ]
function Invoke-Trip($cfg, [string]$path, [string]$how) {
    $t0 = [DateTime]::UtcNow
    if ($cfg.mode -eq 'off') { Write-Log $cfg "TRIP ignored (mode off): $path $how"; return }
    $cmd = @($cfg.trip_command) + @('--path', (To-Wsl $path), '--reason', $how, '--source', 'windows')
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $cmd[0]
    $psi.Arguments = (($cmd | Select-Object -Skip 1) | ForEach-Object { Quote $_ }) -join ' '
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $why = $null
    try {
        $p = [Diagnostics.Process]::Start($psi)
        if (-not $p.WaitForExit(30000)) { $why = 'wsl.exe did not answer within 30 s' }
        elseif ($p.ExitCode -ne 0) { $why = "exit $($p.ExitCode): " + ($p.StandardError.ReadToEnd() + $p.StandardOutput.ReadToEnd()).Trim() }
    } catch { $why = "wsl.exe could not start: $($_.Exception.Message)" }
    $ms = [int]([DateTime]::UtcNow - $t0).TotalMilliseconds
    if ($why) {
        Write-Log $cfg "TRIP NOT FORWARDED ($ms ms): $path $how :: $why"
        $title = $(if ($cfg.drill) { 'DRILL . ' } else { '' }) + 'SENTINEL TRIPWIRE . E: . WSL NOT REACHED'
        Show-Popup $title ("A sentinel on E: went: $path ($how).`n`nThe WSL halt could not be reached, so NOTHING was frozen: " +
            "$why`n`nCheck at once. In WSL: oc.sh tripwire status. Log: $($cfg.log)")
    } else {
        Write-Log $cfg "TRIP forwarded to WSL in $ms ms: $path $how"
    }
}

function Write-State($cfg, $rows, [string]$armedAt) {
    $state = [ordered]@{ pid = $PID; config = $Config; mode = $cfg.mode; drill = [bool]$cfg.drill; armed_at = $armedAt
        heartbeat_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ'); sentinels = @($rows) }
    $tmp = $cfg.state + '.tmp'
    ($state | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $tmp -Encoding UTF8
    Move-Item -LiteralPath $tmp -Destination $cfg.state -Force
    $script:lastBeat = Get-Date
}

# The 5-minute housekeeping: re-arm a folder that came back, else refresh state.json (the heartbeat status reads).
function Heartbeat($cfg) {
    $again = $false
    foreach ($r in $script:rows) { if ((-not $r.watched) -and (Test-Path -LiteralPath $r.folder -PathType Container)) { $again = $true } }
    if ($again) { Arm-Watchers $cfg } else { Write-State $cfg $script:rows $script:armedAt }
}

function New-Watch([string]$dir, [hashtable]$data) {
    $w = New-Object IO.FileSystemWatcher $dir
    $w.NotifyFilter = [IO.NotifyFilters]'FileName, DirectoryName'
    $w.IncludeSubdirectories = $false
    $w.InternalBufferSize = 65536
    foreach ($ev in 'Deleted', 'Renamed', 'Created', 'Error') {
        Register-ObjectEvent -InputObject $w -EventName $ev -SourceIdentifier ("tw." + [guid]::NewGuid()) -MessageData $data | Out-Null
    }
    $w.EnableRaisingEvents = $true
    $w
}

# @beacon[
#   id=oc-tripwire@Arm-Watchers,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=(Re)arms every E: watch: a FileSystemWatcher on each sentinel's folder (the sentinel deleted or moved away), on its parent (the folder itself going, or coming back), on the nearest existing ancestor of a missing folder (re-arm when it returns), and on the config file (a mode switch or a new list). Writes state.json, which oc.sh tripwire status reads.,
# ]
function Arm-Watchers($cfg) {
    Get-EventSubscriber | Where-Object { $_.SourceIdentifier -like 'tw.*' } | Unregister-Event
    Get-Event | Where-Object { $_.SourceIdentifier -like 'tw.*' } | Remove-Event
    foreach ($w in $script:watchers) { $w.Dispose() }
    $script:watchers = @()
    $script:present = @{}
    $rows = @()
    $script:watchers += New-Watch (Split-Path -Parent $Config) @{ kind = 'config'; name = (Split-Path -Leaf $Config) }
    foreach ($folder in $cfg.folders) {
        $sentinel = Join-Path $folder $cfg.sentinel_name
        $row = [ordered]@{ folder = $folder; sentinel = $sentinel; present = $false; watched = $false; pending_on = $null }
        if (Test-Path -LiteralPath $folder -PathType Container) {
            $script:watchers += New-Watch $folder @{ kind = 'folder'; folder = $folder; name = $cfg.sentinel_name }
            $parent = Split-Path -Parent $folder
            $script:watchers += New-Watch $parent @{ kind = 'parent'; folder = $folder; name = (Split-Path -Leaf $folder) }
            $row.present = Test-Path -LiteralPath $sentinel
            $row.watched = $true
        } else {
            $anc = Split-Path -Parent $folder
            while ($anc -and -not (Test-Path -LiteralPath $anc -PathType Container)) { $anc = Split-Path -Parent $anc }
            if ($anc) { $script:watchers += New-Watch $anc @{ kind = 'pending'; folder = $folder; name = '' }; $row.pending_on = $anc }
        }
        $script:present[$sentinel] = $row.present
        if ($row.present) { $script:tripped.Remove($sentinel) }   # back in place: its next loss trips again
        $rows += $row
    }
    $script:rows = $rows
    $script:armedAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
    Write-State $cfg $rows $script:armedAt
    $n = @($rows | Where-Object { $_.present -and $_.watched }).Count
    Write-Log $cfg "armed . mode $($cfg.mode) . $n/$(@($rows).Count) E: sentinels present and watched . pid $PID"
}

# @beacon[
#   id=oc-tripwire@Watch-Loop,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=The Windows watcher's event loop (what the logon task runs): blocks on FileSystemWatcher events and classifies each one: the sentinel Deleted (a move to another folder or the Recycle Bin is a Delete too) or Renamed away, its folder Deleted or Renamed away, which trip through Invoke-Trip; a folder created or the config changed, which re-arm; a watcher Error (buffer overflow), which re-checks every sentinel and trips any that went missing. A 5-minute heartbeat (Heartbeat) refreshes state.json and re-arms a folder that came back, on any loop pass once 300 s have passed since the last write, events or not; it never detects.,
# ]
function Watch-Loop {
    $mutex = New-Object Threading.Mutex($false, ('Local\oc-tripwire-' + [Math]::Abs($Config.ToLower().GetHashCode())))
    if (-not $mutex.WaitOne(0)) { exit 0 }   # another watcher already runs on this config
    $cfg = Read-Config
    $script:watchers = @()
    $script:tripped = @{}
    Arm-Watchers $cfg
    $start = Get-Date
    while ($true) {
        # Wait no longer than the next heartbeat is due: a steady stream of ignored events (git's own writes in a
        # watched .git\) must never keep state.json from refreshing, or status reads a live watcher as dead.
        $wait = [Math]::Max(1, [Math]::Ceiling(300 - ((Get-Date) - $script:lastBeat).TotalSeconds))
        if ($ExitAfterSeconds -gt 0) {
            $left = $ExitAfterSeconds - ((Get-Date) - $start).TotalSeconds
            if ($left -le 0) { Write-Log $cfg 'exit (drill time limit)'; break }
            $wait = [Math]::Min($wait, [Math]::Ceiling($left))
        }
        $e = Wait-Event -Timeout $wait
        if (((Get-Date) - $script:lastBeat).TotalSeconds -ge 300) { Heartbeat $cfg }   # on any pass, event or not
        if (-not $e) { continue }
        Remove-Event -EventIdentifier $e.EventIdentifier
        $d = $e.MessageData; $a = $e.SourceEventArgs
        $trips = @(); $rearm = $false
        if ($a -is [IO.ErrorEventArgs]) {
            Write-Log $cfg "watcher error: $($a.GetException().Message); re-checking every sentinel"
            foreach ($s in @($script:present.Keys)) { if ($script:present[$s] -and -not (Test-Path -LiteralPath $s)) { $trips += ,@($s, 'missing after a watcher error') } }
            $rearm = $true
        } elseif ($d.kind -eq 'config') {
            if ($a.Name -eq $d.name -and $a.ChangeType -ne 'Deleted') {
                try { $cfg = Read-Config; Write-Log $cfg "config reloaded . mode $($cfg.mode)"; $rearm = $true } catch { Write-Log $cfg "config reload failed: $($_.Exception.Message)" }
            }
        } elseif ($d.kind -eq 'folder') {
            $s = Join-Path $d.folder $d.name
            if ($a.ChangeType -eq 'Deleted' -and $a.Name -eq $d.name) { $trips += ,@($s, 'deleted or moved to another folder') }
            elseif ($a.ChangeType -eq 'Renamed' -and $a.OldName -eq $d.name) { $trips += ,@($s, "renamed to $($a.Name)") }
            elseif (($a.ChangeType -eq 'Created' -or $a.ChangeType -eq 'Renamed') -and $a.Name -eq $d.name) { $rearm = $true }
        } elseif ($d.kind -eq 'parent') {
            if ($a.ChangeType -eq 'Deleted' -and $a.Name -eq $d.name) { $trips += ,@($d.folder, 'its folder deleted or moved away'); $rearm = $true }
            elseif ($a.ChangeType -eq 'Renamed' -and $a.OldName -eq $d.name) { $trips += ,@($d.folder, "its folder renamed to $($a.Name)"); $rearm = $true }
            elseif (($a.ChangeType -eq 'Created' -or $a.ChangeType -eq 'Renamed') -and $a.Name -eq $d.name) { $rearm = $true }
        } elseif ($d.kind -eq 'pending') {
            if ($a.ChangeType -eq 'Created' -or $a.ChangeType -eq 'Renamed') { $rearm = $true }
        }
        foreach ($t in $trips) {
            $key = $t[0]
            if ($script:tripped.ContainsKey($key) -and ((Get-Date) - $script:tripped[$key]).TotalSeconds -lt 60) { continue }
            $script:tripped[$key] = Get-Date
            Write-Log $cfg "TRIP . mode $($cfg.mode) . $($t[0]) $($t[1])"
            Invoke-Trip $cfg $t[0] $t[1]
            if ($script:present.ContainsKey($t[0])) { $script:present[$t[0]] = $false }
        }
        if ($rearm) { Arm-Watchers $cfg }
    }
}

if ($Run) { Watch-Loop; exit 0 }

if ($Install) {
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
    $action = New-ScheduledTaskAction -Execute $conhost -Argument (
        "--headless `"$powershell`" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Run")
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue   # a redeploy runs the new copy
    # Stopping the task ends its conhost, not the PowerShell beneath it, whose mutex would turn the new copy away:
    # stop the running watcher itself, by the exact PID its state.json names, if its command line is this watcher's.
    try {
        $old = (Get-Content -Raw -LiteralPath (Join-Path $here 'state.json') | ConvertFrom-Json).pid
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$old" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -like '*oc_tripwire_watch.ps1*-Run*' -and $proc.CommandLine -notlike '*-Config*') {
            Stop-Process -Id $old -Force; Start-Sleep -Milliseconds 500
        }
    } catch { }
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Force -Description ('The sentinel tripwire for E: (opencode-companion scripts/windows/oc_tripwire_watch.ps1): ' +
        'a delete or move of an E: sentinel trips the WSL halt. Config and log: C:\ProgramData\oc-tripwire\.') | Out-Null
    Start-ScheduledTask -TaskName $taskName
    $Status = $true
}
if ($Uninstall) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false; "Removed $taskName"; exit 0 }
if ($Status) {
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $t) { 'task: not registered'; exit 1 }
    $i = Get-ScheduledTaskInfo -TaskName $taskName
    "task: $($t.State) . last run $($i.LastRunTime) . last result $($i.LastTaskResult)"
    exit 0
}
