# oc_tripwire_watch.ps1 - the sentinel tripwire's Windows side (opencode-companion; docs/tripwire.md).
# WSL sees no file events on /mnt/e (9p drvfs), but Windows does: a FileSystemWatcher here sees a delete or move of an
# E: sentinel whether it came from WSL or from Windows (Explorer, the Recycle Bin), and trips the WSL halt through
# `oc_tripwire.py trip` (the watcher's inbox door). If WSL cannot be reached, it shows its own pop-up and logs why.
# Deployed by `oc.sh tripwire install` to C:\ProgramData\oc-tripwire\ with config.json (written there from
# /etc/oc-tripwire/sentinels.toml), and run directly at interactive sign-in by the scheduled task oc-tripwire-e.
# Armed status is answered directly by this watcher over user-ACL named pipe \\.\pipe\<cfg.pipe> (opened strictly
# after every configured E: folder is armed; zero state files or heartbeats).
#   -Run [-Config PATH]                 the watcher itself (the drill runs one on its own config)
#   -Install | -Uninstall | -Status     the per-user logon task (run from PowerShell, not as administrator)
param([switch]$Run, [switch]$Install, [switch]$Uninstall, [switch]$Status, [string]$Config = '')
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $PSCommandPath
if (-not $Config) { $Config = Join-Path $here 'config.json' }
$taskName = 'oc-tripwire-e'
$validModes = @('halt', 'observe', 'off')

$script:watchers = @()
$script:tripped = @{}
$script:pipeServer = $null
$script:activeConfig = $null

function Read-Config {
    if (-not (Test-Path -LiteralPath $Config -PathType Leaf)) {
        throw "Tripwire config file missing: $Config"
    }
    $cfg = Get-Content -Raw -LiteralPath $Config | ConvertFrom-Json
    if ($null -eq $cfg) {
        throw "Tripwire config is empty or null: $Config"
    }
    if (-not ($cfg.mode -is [string]) -or ($validModes -notcontains $cfg.mode)) {
        throw "Tripwire config invalid mode '$($cfg.mode)' in $Config (expected halt, observe, or off)"
    }
    if (-not ($cfg.sentinel_name -is [string]) -or [string]::IsNullOrWhiteSpace($cfg.sentinel_name)) {
        throw "Tripwire config missing non-empty sentinel_name in $Config"
    }
    if (-not ($cfg.pipe -is [string]) -or [string]::IsNullOrWhiteSpace($cfg.pipe)) {
        throw "Tripwire config missing non-empty pipe name in $Config"
    }
    if (-not ($cfg.log -is [string]) -or [string]::IsNullOrWhiteSpace($cfg.log)) {
        throw "Tripwire config missing non-empty log path in $Config"
    }
    $folders = @($cfg.folders)
    if ($folders.Count -eq 0) {
        throw "Tripwire config requires at least one configured E: folder in $Config"
    }
    foreach ($f in $folders) {
        if (-not ($f -is [string]) -or [string]::IsNullOrWhiteSpace($f)) {
            throw "Tripwire config contains an empty or non-string folder entry in $Config"
        }
    }
    $tripCmd = @($cfg.trip_command)
    if ($tripCmd.Count -eq 0) {
        throw "Tripwire config requires a non-empty trip_command array in $Config"
    }
    foreach ($arg in $tripCmd) {
        if (-not ($arg -is [string]) -or [string]::IsNullOrWhiteSpace($arg)) {
            throw "Tripwire config contains an empty or non-string trip_command entry in $Config"
        }
    }
    return $cfg
}

function Write-Log($cfg, [string]$line) {
    $entry = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ') + ' ' + $line
    try {
        if ((Test-Path -LiteralPath $cfg.log) -and (Get-Item -LiteralPath $cfg.log).Length -gt 262144) {
            Move-Item -LiteralPath $cfg.log -Destination ($cfg.log + '.1') -Force
        }
        Add-Content -LiteralPath $cfg.log -Value $entry
    } catch {
        [Console]::Error.WriteLine("oc_tripwire_watch log write failed ($($cfg.log)): $($_.Exception.Message) | $entry")
        throw
    }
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
#   comment=Forwards one E: event to the WSL halt: runs the config's trip_command (wsl.exe ... oc_tripwire.py trip --path P --reason R --source windows) and waits for exit without an unapproved wall-clock timeout; WSL not reached or a non-zero exit shows a Windows pop-up and logs why. Mode off logs only.,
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
    $p = $null
    try {
        $p = [Diagnostics.Process]::Start($psi)
        $stdoutTask = $p.StandardOutput.ReadToEndAsync()
        $stderrTask = $p.StandardError.ReadToEndAsync()
        $p.WaitForExit()
        $outText = $stdoutTask.GetAwaiter().GetResult()
        $errText = $stderrTask.GetAwaiter().GetResult()
        if ($p.ExitCode -ne 0) {
            $why = "exit $($p.ExitCode): " + ($errText + $outText).Trim()
        }
    } catch {
        $why = "wsl.exe could not start: $($_.Exception.Message)"
    } finally {
        if ($null -ne $p) { $p.Dispose() }
    }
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

function New-Watch([string]$dir, [hashtable]$data) {
    $w = New-Object IO.FileSystemWatcher $dir
    $events = @('Deleted', 'Renamed', 'Created', 'Error')
    if ($data.kind -eq 'config') {
        $w.NotifyFilter = [IO.NotifyFilters]'FileName, LastWrite'
        $events += 'Changed'
    } else {
        $w.NotifyFilter = [IO.NotifyFilters]'FileName, DirectoryName'
    }
    $w.IncludeSubdirectories = $false
    $w.InternalBufferSize = 65536
    foreach ($ev in $events) {
        Register-ObjectEvent -InputObject $w -EventName $ev -SourceIdentifier ("tw." + [guid]::NewGuid()) -MessageData $data | Out-Null
    }
    $w.EnableRaisingEvents = $true
    $w
}

function Dispose-Watchers {
    Get-EventSubscriber | Where-Object { $_.SourceIdentifier -like 'tw.*' } | Unregister-Event
    Get-Event | Where-Object { $_.SourceIdentifier -like 'tw.*' } | Remove-Event
    foreach ($w in $script:watchers) {
        if ($null -ne $w) { $w.Dispose() }
    }
    $script:watchers = @()
}

# @beacon[
#   id=oc-tripwire@Arm-Watchers,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Fail-closed E: watcher arming: arms FileSystemWatcher on the config dir, every configured E: folder, and each folder's parent; throws and disposes all watchers on any missing folder or arming failure (zero pending mode, zero state file), returning the exact armed folder list.,
# ]
function Arm-Watchers($cfg) {
    Dispose-Watchers
    $armedFolders = New-Object 'System.Collections.Generic.List[string]'
    try {
        $cfgDir = Split-Path -Parent $Config
        if (-not $cfgDir -or -not (Test-Path -LiteralPath $cfgDir -PathType Container)) {
            throw "Config directory does not exist: $cfgDir"
        }
        $script:watchers += New-Watch $cfgDir @{ kind = 'config'; name = (Split-Path -Leaf $Config) }
        foreach ($folder in @($cfg.folders)) {
            if (-not (Test-Path -LiteralPath $folder -PathType Container)) {
                throw "Configured E: folder missing or not a directory: $folder"
            }
            $parent = Split-Path -Parent $folder
            if (-not $parent -or -not (Test-Path -LiteralPath $parent -PathType Container)) {
                throw "Parent directory missing for configured E: folder: $folder"
            }
            $script:watchers += New-Watch $folder @{ kind = 'folder'; folder = $folder; name = $cfg.sentinel_name }
            $script:watchers += New-Watch $parent @{ kind = 'parent'; folder = $folder; name = (Split-Path -Leaf $folder) }
            $sentinel = Join-Path $folder $cfg.sentinel_name
            if (Test-Path -LiteralPath $sentinel) {
                $script:tripped.Remove($sentinel)
            }
            $armedFolders.Add([string]$folder)
        }
    } catch {
        Dispose-Watchers
        throw
    }
    $result = [string[]]$armedFolders.ToArray()
    Write-Log $cfg "armed . mode $($cfg.mode) . $($result.Count) E: folder(s) watched . pid $PID"
    return ,$result
}

function Stop-ArmedPipeServer {
    if ($null -eq $script:pipeServer) { return }
    $srv = $script:pipeServer
    $script:pipeServer = $null
    try {
        [void]$srv.stopEvent.Set()
        [void]$srv.ps.EndInvoke($srv.handle)
    } finally {
        $srv.ps.Dispose()
        $srv.runspace.Close()
        $srv.runspace.Dispose()
        $srv.stopEvent.Dispose()
        $srv.readyEvent.Dispose()
    }
}

# @beacon[
#   id=oc-tripwire@Start-ArmedPipeServer,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Opens user-ACL-only named pipe \\.\pipe\<cfg.pipe> strictly after Arm-Watchers succeeds on every configured E: folder; serves one immutable UTF-8-without-BOM JSON line {pid, armed} per connection from a background Runspace, draining each reply via WaitForPipeDrain before disconnecting, with zero timeouts or sleeps.,
# ]
function Start-ArmedPipeServer($cfg, [string[]]$armedFolders) {
    Stop-ArmedPipeServer
    $pipeName = [string]$cfg.pipe
    $currentUserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $pipeSecurity = New-Object System.IO.Pipes.PipeSecurity
    $pipeSecurity.SetAccessRuleProtection($true, $false)
    $accessRule = New-Object System.IO.Pipes.PipeAccessRule(
        $currentUserSid,
        [System.IO.Pipes.PipeAccessRights]::FullControl,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $pipeSecurity.AddAccessRule($accessRule)

    # Pre-serialize the immutable armed payload on the main thread using UTF-8 without BOM.
    $payload = [ordered]@{
        pid   = [int]$PID
        armed = [string[]]@($armedFolders)
    }
    $jsonLine = ($payload | ConvertTo-Json -Compress)
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    $payloadBytes = $utf8NoBom.GetBytes($jsonLine + "`n")

    $stopEvent = New-Object System.Threading.ManualResetEvent($false)
    $readyEvent = New-Object System.Threading.ManualResetEvent($false)
    $startupState = [hashtable]::Synchronized(@{ error = $null })

    $runspace = [runspacefactory]::CreateRunspace()
    $runspace.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $runspace

    $serverScript = {
        param([string]$pipeName, [byte[]]$payloadBytes, $pipeSecurity, $stopEvent, $readyEvent, $startupState)

        function New-PipeStream {
            New-Object System.IO.Pipes.NamedPipeServerStream(
                $pipeName,
                [System.IO.Pipes.PipeDirection]::Out,
                4,
                [System.IO.Pipes.PipeTransmissionMode]::Byte,
                [System.IO.Pipes.PipeOptions]::Asynchronous,
                0,
                4096,
                $pipeSecurity
            )
        }

        $pipe = $null
        $ar = $null
        try {
            $pipe = New-PipeStream
            $ar = $pipe.BeginWaitForConnection($null, $null)
        } catch {
            $startupState.error = $_.Exception.Message
            [void]$readyEvent.Set()
            if ($null -ne $pipe) { $pipe.Dispose() }
            return
        }
        [void]$readyEvent.Set()

        $handles = [System.Threading.WaitHandle[]]@($stopEvent, $ar.AsyncWaitHandle)
        while ($true) {
            $idx = [System.Threading.WaitHandle]::WaitAny($handles)
            if ($idx -eq 0) {
                $pipe.Dispose()
                break
            }
            $connected = $pipe
            $pipe = $null
            try {
                $connected.EndWaitForConnection($ar)
            } catch {
                [Console]::Error.WriteLine("oc_tripwire_watch pipe accept failed: $($_.Exception.Message)")
                $connected.Dispose()
                if ($stopEvent.WaitOne(0)) { break }
                $pipe = New-PipeStream
                $ar = $pipe.BeginWaitForConnection($null, $null)
                $handles = [System.Threading.WaitHandle[]]@($stopEvent, $ar.AsyncWaitHandle)
                continue
            }
            if (-not $stopEvent.WaitOne(0)) {
                $pipe = New-PipeStream
                $ar = $pipe.BeginWaitForConnection($null, $null)
                $handles = [System.Threading.WaitHandle[]]@($stopEvent, $ar.AsyncWaitHandle)
            }
            try {
                $connected.Write($payloadBytes, 0, $payloadBytes.Length)
                $connected.WaitForPipeDrain()
                if ($connected.IsConnected) { $connected.Disconnect() }
            } catch [System.IO.IOException] {
                [Console]::Error.WriteLine("oc_tripwire_watch pipe client disconnected: $($_.Exception.Message)")
            } finally {
                $connected.Dispose()
            }
            if ($null -eq $pipe) { break }
        }
    }

    [void]$ps.AddScript($serverScript).AddArgument($pipeName).AddArgument($payloadBytes).AddArgument($pipeSecurity).AddArgument($stopEvent).AddArgument($readyEvent).AddArgument($startupState)
    $handle = $ps.BeginInvoke()
    [void]$readyEvent.WaitOne()

    if ($null -ne $startupState.error) {
        try { [void]$ps.EndInvoke($handle) } finally {
            $ps.Dispose()
            $runspace.Close()
            $runspace.Dispose()
            $stopEvent.Dispose()
            $readyEvent.Dispose()
        }
        throw "Failed to open armed named pipe \\.\pipe\${pipeName}: $($startupState.error)"
    }

    $script:pipeServer = @{
        pipeName   = $pipeName
        runspace   = $runspace
        ps         = $ps
        handle     = $handle
        stopEvent  = $stopEvent
        readyEvent = $readyEvent
    }
    Write-Log $cfg "pipe listening . \\.\pipe\$pipeName . pid $PID"
    [Console]::Out.WriteLine("READY pid=$PID pipe=$pipeName")
}

# @beacon[
#   id=oc-tripwire@Watch-Loop,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Fail-closed E: watcher event loop: validates config, arms every configured E: folder, opens the user-ACL named pipe strictly after arming, blocks on Wait-Event with zero heartbeat or 60 s debounce, trips once-until-restored on sentinel or folder loss, fails closed on config reload errors, and on FileSystemWatcher Error checks every configured E: sentinel via Test-Path and forwards trips before stopping the pipe and exiting non-zero.,
# ]
function Watch-Loop {
    $mutex = New-Object Threading.Mutex($false, ('Local\oc-tripwire-' + [Math]::Abs($Config.ToLower().GetHashCode())))
    $acquired = $false
    try {
        $acquired = $mutex.WaitOne(0)
        if (-not $acquired) {
            [Console]::Error.WriteLine("oc_tripwire_watch: another watcher already holds the mutex for $Config")
            exit 1
        }
        $cfg = Read-Config
        $script:activeConfig = $cfg
        $script:watchers = @()
        $script:tripped = @{}
        $armedFolders = Arm-Watchers $cfg
        Start-ArmedPipeServer $cfg $armedFolders

        while ($true) {
            $e = Wait-Event
            Remove-Event -EventIdentifier $e.EventIdentifier
            $d = $e.MessageData
            $a = $e.SourceEventArgs
            $trips = @()
            $rearm = $false

            if ($a -is [IO.ErrorEventArgs]) {
                $errObj = $a.GetException()
                $errMsg = if ($null -ne $errObj) { $errObj.Message } else { 'unknown FileSystemWatcher error' }
                Write-Log $cfg "watcher error: $errMsg; checking every configured E: sentinel before exiting"
                foreach ($folder in @($cfg.folders)) {
                    $sentinel = Join-Path $folder $cfg.sentinel_name
                    if (-not (Test-Path -LiteralPath $sentinel)) {
                        Write-Log $cfg "TRIP . mode $($cfg.mode) . $sentinel missing after a watcher error"
                        Invoke-Trip $cfg $sentinel 'missing after a watcher error'
                    }
                }
                Stop-ArmedPipeServer
                Dispose-Watchers
                exit 1
            } elseif ($d.kind -eq 'config') {
                if ($a.Name -eq $d.name -and $a.ChangeType -eq 'Deleted') {
                    Write-Log $cfg "config file deleted: $Config; exiting non-zero"
                    Stop-ArmedPipeServer
                    Dispose-Watchers
                    exit 1
                } elseif ($a.Name -eq $d.name) {
                    Stop-ArmedPipeServer
                    $cfg = Read-Config
                    $script:activeConfig = $cfg
                    Write-Log $cfg "config reloaded . mode $($cfg.mode)"
                    $armedFolders = Arm-Watchers $cfg
                    Start-ArmedPipeServer $cfg $armedFolders
                }
            } elseif ($d.kind -eq 'folder') {
                $s = Join-Path $d.folder $d.name
                if ($a.ChangeType -eq 'Deleted' -and $a.Name -eq $d.name) {
                    $trips += ,@($s, 'deleted or moved to another folder')
                } elseif ($a.ChangeType -eq 'Renamed' -and $a.OldName -eq $d.name) {
                    $trips += ,@($s, "renamed to $($a.Name)")
                } elseif (($a.ChangeType -eq 'Created' -or $a.ChangeType -eq 'Renamed') -and $a.Name -eq $d.name) {
                    $script:tripped.Remove($s)
                    Write-Log $cfg "sentinel restored: $s"
                    [Console]::Out.WriteLine("RESTORED $s")
                }
            } elseif ($d.kind -eq 'parent') {
                if ($a.ChangeType -eq 'Deleted' -and $a.Name -eq $d.name) {
                    $trips += ,@($d.folder, 'its folder deleted or moved away')
                    $rearm = $true
                } elseif ($a.ChangeType -eq 'Renamed' -and $a.OldName -eq $d.name) {
                    $trips += ,@($d.folder, "its folder renamed to $($a.Name)")
                    $rearm = $true
                } elseif (($a.ChangeType -eq 'Created' -or $a.ChangeType -eq 'Renamed') -and $a.Name -eq $d.name) {
                    $rearm = $true
                }
            }

            foreach ($t in $trips) {
                $key = $t[0]
                if ($script:tripped.ContainsKey($key)) { continue }
                $script:tripped[$key] = $true
                Write-Log $cfg "TRIP . mode $($cfg.mode) . $($t[0]) $($t[1])"
                Invoke-Trip $cfg $t[0] $t[1]
            }

            if ($rearm) {
                Stop-ArmedPipeServer
                $armedFolders = Arm-Watchers $cfg
                Start-ArmedPipeServer $cfg $armedFolders
            }
        }
    } finally {
        Stop-ArmedPipeServer
        Dispose-Watchers
        if ($acquired) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Get-RegisteredTaskOrNull([string]$name) {
    try {
        return Get-ScheduledTask -TaskName $name
    } catch {
        if ($_.CategoryInfo.Category -eq [System.Management.Automation.ErrorCategory]::ObjectNotFound) {
            return $null
        }
        throw
    }
}

if ($Run) {
    try {
        Watch-Loop
        exit 0
    } catch {
        $msg = "FATAL: $($_.Exception.Message)"
        [Console]::Error.WriteLine($msg)
        if ($null -ne $script:activeConfig -and $script:activeConfig.log) {
            try {
                Write-Log $script:activeConfig $msg
            } catch {
                [Console]::Error.WriteLine("FATAL log write failed: $($_.Exception.Message)")
            }
        }
        exit 1
    }
}

if ($Install) {
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $action = New-ScheduledTaskAction -Execute $conhost -Argument (
        "--headless `"$powershell`" -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Run")
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    # 15-s15:203 - no ExecutionTimeLimit on oc-tripwire-e (Dan's approved timeout exceptions exclude oc-tripwire-e).
    $settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -DontStopOnIdleEnd -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

    $existing = Get-RegisteredTaskOrNull $taskName
    if ($null -ne $existing -and $existing.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName
    }

    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Force -Description ('The sentinel tripwire for E: (opencode-companion scripts/windows/oc_tripwire_watch.ps1): ' +
        'a delete or move of an E: sentinel trips the WSL halt. Config and log: C:\ProgramData\oc-tripwire\.') | Out-Null
    Start-ScheduledTask -TaskName $taskName

    $t = Get-ScheduledTask -TaskName $taskName
    $i = Get-ScheduledTaskInfo -TaskName $taskName
    "task: $($t.State) . last run $($i.LastRunTime) . last result $($i.LastTaskResult)"
    if ($t.State -ne 'Running') {
        throw "Scheduled task '$taskName' is not running after start (state: $($t.State), last result: $($i.LastTaskResult))"
    }
    exit 0
}

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    "Removed $taskName"
    exit 0
}

if ($Status) {
    $t = Get-RegisteredTaskOrNull $taskName
    if ($null -eq $t) { 'task: not registered'; exit 1 }
    $i = Get-ScheduledTaskInfo -TaskName $taskName
    "task: $($t.State) . last run $($i.LastRunTime) . last result $($i.LastTaskResult)"
    exit 0
}
