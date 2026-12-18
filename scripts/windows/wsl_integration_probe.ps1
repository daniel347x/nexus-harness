param([ValidateSet('sample', 'evidence')][string]$Mode = 'sample')
# Read-only native half of windows_watch revision 1. No scheduled task or persistent process.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$result = [ordered]@{ started_utc = [DateTime]::UtcNow.ToString('o') }

function Read-Section([scriptblock]$Read) {
    $start = [DateTime]::UtcNow.ToString('o')
    try {
        $data = & $Read
        return @{ ok = $true; data = @($data); started_utc = $start; finished_utc = [DateTime]::UtcNow.ToString('o') }
    } catch {
        return @{ ok = $false; error = $_.ToString(); started_utc = $start; finished_utc = [DateTime]::UtcNow.ToString('o') }
    }
}

if ($Mode -eq 'sample') {
    $pending = @{}
    try {
        foreach ($entry in @{ app = 9911; control = 4096 }.GetEnumerator()) {
            try {
                $info = [Diagnostics.ProcessStartInfo]::new()
                $info.FileName = 'curl.exe'
                $info.Arguments = '--silent --show-error --noproxy "*" --max-time 20 --output NUL --write-out "%{json}" http://127.0.0.1:' + $entry.Value + '/'
                $info.UseShellExecute = $false
                $info.RedirectStandardOutput = $true
                $info.RedirectStandardError = $true
                $process = [Diagnostics.Process]::new()
                $process.StartInfo = $info
                $start = [DateTime]::UtcNow.ToString('o')
                [void]$process.Start()
                $pending[$entry.Key] = @{
                    process = $process; started_utc = $start
                    stdout = $process.StandardOutput.ReadToEndAsync()
                    stderr = $process.StandardError.ReadToEndAsync()
                }
            } catch {
                $result[$entry.Key] = @{ outcome = 'unavailable'; status = $null; error = $_.ToString() }
            }
        }
        foreach ($name in @('app', 'control')) {
            if (-not $pending.ContainsKey($name)) { continue }
            $p = $pending[$name]
            try {
                $p.process.WaitForExit()
                $native = $p.stdout.GetAwaiter().GetResult() | ConvertFrom-Json
                $errorText = $p.stderr.GetAwaiter().GetResult()
                $status = [int]$native.http_code
                $result[$name] = @{
                    outcome = $(if ($p.process.ExitCode -eq 28) { 'timeout' }
                        elseif ($p.process.ExitCode -eq 0 -and $status -ge 200 -and $status -lt 300) { 'success' }
                        else { 'failed' })
                    status = $status; error = $errorText; elapsed_s = $native.time_total
                }
            } catch {
                $result[$name] = @{ outcome = 'unavailable'; status = $null; error = $_.ToString() }
            }
            $result[$name].started_utc = $p.started_utc
            $result[$name].finished_utc = [DateTime]::UtcNow.ToString('o')
        }
    } finally { foreach ($p in $pending.Values) { $p.process.Dispose() } }
} else {
    # Keep both native inventories: Get-NetTCPConnection can omit a duplicate netstat listener.
    $result.tcp = Read-Section {
        Get-NetTCPConnection | Select-Object LocalAddress,LocalPort,RemoteAddress,RemotePort,State,OwningProcess,CreationTime
    }
    $result.netstat = Read-Section { & netstat.exe -ano; if ($LASTEXITCODE) { throw "netstat exit $LASTEXITCODE" } }
    $result.processes = Read-Section {
        $owners = @()
        if ($result.tcp.ok) { $owners = @($result.tcp.data | Select-Object -ExpandProperty OwningProcess -Unique) }
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -eq 'wslrelay.exe' -or $_.ProcessId -in $owners
        } | Select-Object ProcessId,Name,CreationDate,@{n='CommandLine';e={if ($_.Name -eq 'wslrelay.exe') { $_.CommandLine }}}
    }
    $result.windows_version = Read-Section {
        Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,OSArchitecture
    }
    $result.wsl_version = Read-Section { & wsl.exe --version; if ($LASTEXITCODE) { throw "wsl version exit $LASTEXITCODE" } }
    $result.events = Read-Section {
        $logs = @(Get-WinEvent -ListLog * -ErrorAction SilentlyContinue | Where-Object {
            $_.IsEnabled -and $_.LogName -match 'WSL|Lxss|Hyper-V|NetworkProfile'
        } | Select-Object -ExpandProperty LogName)
        foreach ($log in @('System') + $logs) {
            $section = Read-Section {
                Get-WinEvent -FilterHashtable @{LogName=$log; StartTime=(Get-Date).AddHours(-1)} -ErrorAction Stop |
                    Where-Object { $log -ne 'System' -or $_.ProviderName -match 'WSL|Lxss|Hyper-V|Power|Network|Tcpip' } |
                    Select-Object TimeCreated,ProviderName,Id,LevelDisplayName,Message
            }
            @{ log = $log; observation = $section }
        }
    }
}
$result.finished_utc = [DateTime]::UtcNow.ToString('o')
$result | ConvertTo-Json -Depth 12 -Compress
