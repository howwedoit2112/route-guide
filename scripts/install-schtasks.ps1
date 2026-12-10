<#
  Route Guide server -- start-at-boot scheduled task.

  Run ONCE, elevated (Derek's step -- this file is deliberately not run by the
  agent, because creating a SYSTEM task needs an administrator shell):

      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-schtasks.ps1

  Creates `RouteGuide-Server` (trigger: at startup, 30 s delay) which starts the
  same hidden launcher the Startup-folder shortcut uses. Everything it needs is
  absolute -- the .cmd hard-codes the log directory, the working directory, the
  database path and the mirror target -- so it works under any principal.

  Why it exists: the Startup `.lnk` fires only at *interactive logon*. After a
  power cut at the lock screen the service stays down until someone logs in.
  This task makes the service survive a reboot with nobody at the keyboard.

  Caveat worth knowing: the task runs as SYSTEM, and a `net use` mapping is
  per-user. If SYSTEM cannot see the share, the mirror's sentinel check fails
  on purpose: /api/health reports mirror="error" and the log says why. The API
  itself keeps serving -- only the NAS copy is missing.
#>

$ErrorActionPreference = 'Stop'

$TaskName = 'RouteGuide-Server'
$CmdPath  = 'C:\Users\Derek\bin\route-guide.cmd'
$VbsPath  = 'C:\Users\Derek\bin\route-guide.vbs'
$LogPath  = 'C:\Users\Derek\AppData\Local\hermes\logs\route-guide.log'

if (-not (Test-Path -LiteralPath $CmdPath)) { throw "missing launcher: $CmdPath" }
if (-not (Test-Path -LiteralPath $VbsPath)) { throw "missing launcher: $VbsPath" }

$action = New-ScheduledTaskAction `
    -Execute 'C:\Windows\System32\wscript.exe' `
    -Argument ('"' + $VbsPath + '"')

$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = 'PT30S'   # let the network stack and drive letters settle

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)   # 0 = run forever

$principal = New-ScheduledTaskPrincipal `
    -UserId 'SYSTEM' `
    -LogonType ServiceAccount `
    -RunLevel Highest

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Route Guide API on 127.0.0.1:9125 (log: $LogPath)" `
    -Force | Out-Null

Write-Host "created scheduled task '$TaskName' (at startup, +30 s, SYSTEM)"
Write-Host "log: $LogPath"
Write-Host "verify: schtasks /Query /TN $TaskName"
