<#
.SYNOPSIS
  Moves the Cloudflare Tunnel connector from the at-logon task to a start-at-boot task.

.DESCRIPTION
  The `Cloudflared_Tunnel` task currently runs `wscript cloudflared-tunnel.vbs` AT LOGON as
  Derek (Interactive only) — so after a reboot the public URL stays down until someone signs
  in. This script re-registers the same action as SYSTEM, at startup (+30 s), and removes
  the at-logon registration. One task, one supervisor loop, one connector — two loops at
  once give duplicate/zombie connectors.

  MUST be run elevated (right-click PowerShell -> Run as administrator):

      powershell -NoProfile -ExecutionPolicy Bypass -File D:\AISHIT\hermesworkspace\projects\route-guide\scripts\install-cloudflared-boot.ps1

  Add -SwitchNow to also stop the loop running in your session and start the new task
  immediately (otherwise the change takes effect at the next boot).

  Rollback:

      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-cloudflared-boot.ps1 -Rollback

  Notes:
    - cloudflared reads C:\Users\Derek\.cloudflared\config.yml (tunnel credentials live there);
      SYSTEM can read that profile — the connector logs to the same hermes\logs dir.
    - Verification after a reboot: `schtasks /Query /TN Cloudflared_Tunnel /V /FO LIST`
      (Run As User: SYSTEM, Schedule Type: At system start up) and
      `curl https://routes.trihardgaming.com/api/health` without signing in.
#>
param(
    [switch]$Rollback,
    [switch]$SwitchNow
)

$ErrorActionPreference = 'Stop'
$TaskName = 'Cloudflared_Tunnel'
$VbsPath  = 'C:\Users\Derek\bin\cloudflared-tunnel.vbs'
$Comment  = 'Cloudflare Tunnel connector: trihardgaming.com subdomains to LAN services'

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    throw 'Not elevated. Right-click PowerShell -> Run as administrator, then run this script again.'
}
if (-not (Test-Path -LiteralPath $VbsPath)) {
    throw "Launcher missing: $VbsPath"
}

function Remove-Task {
    schtasks /Delete /TN $TaskName /F 2>$null | Out-Null
}

function Register-LogonTask {
    Remove-Task
    $action    = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument ('"' + $VbsPath + '"')
    $trigger   = New-ScheduledTaskTrigger -AtLogOn -User 'Derek'
    $principal = New-ScheduledTaskPrincipal -UserId 'Derek' -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Description $Comment -Force | Out-Null
}

function Register-BootTask {
    Remove-Task
    $action    = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument ('"' + $VbsPath + '"')
    $trigger   = New-ScheduledTaskTrigger -AtStartup
    $trigger.Delay = 'PT30S'
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                    -StartWhenAvailable -MultipleInstances IgnoreNew `
                    -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description $Comment -Force | Out-Null
}

if ($Rollback) {
    Register-LogonTask
    Write-Host 'Rolled back: Cloudflared_Tunnel is at-logon again (runs as Derek, interactive).'
    exit 0
}

$before = @(Get-Process -Name cloudflared -ErrorAction SilentlyContinue).Count
Register-BootTask

$t = Get-ScheduledTask -TaskName $TaskName
$who = $t.Principal.UserId
$when = ($t.Triggers | ForEach-Object { $_.CimClass.CimClassName }) -join ', '
Write-Host "Registered: task=$TaskName principal=$who triggers=$when"
Write-Host "cloudflared processes before switch: $before"

if ($SwitchNow) {
    # stop the at-logon loop (cmd /c cloudflared-tunnel.cmd) and its connector
    $oldCmd = Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" |
              Where-Object { $_.CommandLine -like '*cloudflared-tunnel.cmd*' }
    foreach ($p in $oldCmd) {
        Write-Host "Stopping old loop cmd PID $($p.ProcessId)"
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Get-Process -Name cloudflared -ErrorAction SilentlyContinue | ForEach-Object {
        Write-Host "Stopping old connector PID $($_.Id)"
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 12
    $after = @(Get-Process -Name cloudflared -ErrorAction SilentlyContinue).Count
    Write-Host "cloudflared processes after switch: $after  (expect 1)"
    Write-Host 'Check: curl https://routes.trihardgaming.com/api/health'
} else {
    Write-Host ''
    Write-Host 'The task is registered as SYSTEM / at startup. The connector running in THIS'
    Write-Host 'session belongs to the old at-logon loop and keeps working until you reboot.'
    Write-Host 'To cut over now instead:  .\install-cloudflared-boot.ps1 -SwitchNow  (elevated)'
}
