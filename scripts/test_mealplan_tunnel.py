"""Exercise the real Windows task builder without registering or starting a task."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell required")
def test_install_retriggers_stopped_supervisor_indefinitely(tmp_path):
    source = Path(__file__).parent / "windows" / "mealplan_tunnel.ps1"
    # Stage on the runner's temp filesystem: under WSL this exercises a UNC file
    # even when the checkout is on a Windows drive.
    script = tmp_path / source.name
    shutil.copyfile(source, script)
    path = str(script.resolve())
    if os.name != "nt":
        path = subprocess.check_output(["wslpath", "-w", path], text=True).strip()
    # Keep the real trigger/settings constructors: in particular, omitting the
    # repetition duration must produce an indefinite Windows time trigger.
    command = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# Autoload would import the module's exported functions over the doubles below.
Import-Module ScheduledTasks -ErrorAction Stop
function global:Register-ScheduledTask {
    [CmdletBinding()]
    param($TaskName, $Action, $Trigger, $Principal, $Settings, $Description, [switch]$Force)
    $global:registration = [ordered]@{
        name = $TaskName
        action = $Action.Arguments
        triggers = @($Trigger | ForEach-Object {
            @{
                kind = $_.CimClass.CimClassName
                user = $_.UserId
                start = $_.StartBoundary
                interval = $_.Repetition.Interval
                duration = $_.Repetition.Duration
            }
        })
        multipleInstances = [int]$Settings.MultipleInstances
        executionTimeLimit = $Settings.ExecutionTimeLimit
        restartInterval = $Settings.RestartInterval
        restartCount = $Settings.RestartCount
        logonType = [int]$Principal.LogonType
        runLevel = [int]$Principal.RunLevel
        force = [bool]$Force
    }
}
function global:Start-ScheduledTask {
    [CmdletBinding()]
    param($TaskName)
    $global:started = $TaskName
}
foreach ($name in 'Register-ScheduledTask', 'Start-ScheduledTask') {
    if ((Get-Command $name).CommandType -ne 'Function') {
        throw "Scheduler test double is not in effect: $name"
    }
}
& '__SCRIPT__' -Install | Out-Null
$global:registration['started'] = $global:started
$global:registration | ConvertTo-Json -Depth 5 -Compress
""".replace("__SCRIPT__", path.replace("'", "''"))
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    # Like the installed action, set execution policy for this child only. The
    # task constructors stay real and both scheduler writes are still doubles.
    completed = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        text=True, capture_output=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    task = json.loads(completed.stdout)
    assert task["name"] == task["started"] == "mealplan-dashboard-tunnel"
    assert task["force"] is True
    assert f'-File "{path}"' in task["action"]
    assert len(task["triggers"]) == 2
    logon, timer = task["triggers"]
    assert logon["kind"] == "MSFT_TaskLogonTrigger"
    assert logon["user"]
    assert timer["kind"] == "MSFT_TaskTimeTrigger"
    assert timer["start"]
    assert timer["interval"] == "PT1M"
    assert not timer["duration"]  # No finite expiry / daily re-arm gap.
    assert task["multipleInstances"] == 2  # IgnoreNew, never parallel supervisors.
    assert task["executionTimeLimit"] == "PT0S"
    assert task["restartInterval"] == "PT1M"
    assert task["restartCount"] == 999
    assert task["logonType"] == 3  # Interactive token, not stored credentials.
    assert task["runLevel"] == 0  # Limited.
