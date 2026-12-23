<#
  HomeDesk installer for Windows 10/11.

  Run in PowerShell from the HomeDesk folder:
      powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Role both

  -Role agent  : this PC can be controlled (connects to a hub elsewhere)
  -Role hub    : this PC runs the hub (the server your phone/agents connect to)
  -Role both   : both (typical for the always-on home laptop)

  Installs into %LOCALAPPDATA%\HomeDesk and registers Task Scheduler tasks that
  start at logon, restart on failure and never time out. Logs go to
  %LOCALAPPDATA%\HomeDesk\logs.
#>
param(
  [ValidateSet("agent", "hub", "both")] [string]$Role = "both",
  [int]$Port = 8765
)
$ErrorActionPreference = "Stop"
$Src = Split-Path -Parent $PSScriptRoot
$App = Join-Path $env:LOCALAPPDATA "HomeDesk"
$Code = Join-Path $App "app"
$Venv = Join-Path $App "venv"
$Logs = Join-Path $App "logs"

# Registering tasks that run elevated needs administrator rights: ask for them.
$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Write-Host "Administrator rights are needed. Please confirm the Windows prompt; setup continues in a new window."
  Start-Process powershell -Verb RunAs -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass",
    "-File", "`"$PSCommandPath`"", "-Role", $Role, "-Port", $Port)
  exit
}

# When updating: stop what is running, or its files can't be replaced and the old version keeps running.
function Stop-HomeDesk {
  foreach ($n in @("HomeDesk Hub", "HomeDesk Agent")) {
    if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $n }
  }
  Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Code) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Seconds 1
}

function Find-Python {
  foreach ($c in @("py -3", "python")) {
    try {
      $v = & cmd /c "$c --version 2>&1"
      if ($v -match "Python 3\.(1[0-9]|[2-9][0-9])") { return $c }
    } catch {}
  }
  throw "Python 3.10+ not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and re-run."
}

Write-Host "== HomeDesk setup ($Role) ==" -ForegroundColor Cyan
$py = Find-Python
New-Item -ItemType Directory -Force -Path $App, $Logs | Out-Null

Stop-HomeDesk
Write-Host "Copying files to $Code"
if (Test-Path $Code) { Remove-Item -Recurse -Force $Code }
New-Item -ItemType Directory -Force -Path $Code | Out-Null
Copy-Item -Recurse (Join-Path $Src "agent"), (Join-Path $Src "hub"), (Join-Path $Src "web") $Code

if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
  Write-Host "Creating Python environment"
  & cmd /c "$py -m venv `"$Venv`""
}
$VPy = Join-Path $Venv "Scripts\python.exe"
$VPyw = Join-Path $Venv "Scripts\pythonw.exe"
& $VPy -m pip install --upgrade pip --quiet
if ($Role -in @("hub", "both")) { & $VPy -m pip install --quiet -r (Join-Path $Code "hub\requirements.txt") }
if ($Role -in @("agent", "both")) { & $VPy -m pip install --quiet -r (Join-Path $Code "agent\requirements.txt") }

function Register-HomeDeskTask($Name, $Arguments) {
  $action = New-ScheduledTaskAction -Execute $VPyw -Argument $Arguments -WorkingDirectory $Code
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
  # Highest = elevated, so the agent can also control admin windows (Task Manager, installers).
  $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
  Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction SilentlyContinue
  Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
  Start-ScheduledTask -TaskName $Name
  Write-Host "Task '$Name' registered and started" -ForegroundColor Green
}

$HubPy = Join-Path $Code "hub\hub.py"
$AgentPy = Join-Path $Code "agent\agent.py"

if ($Role -in @("hub", "both")) {
  $cfg = Join-Path $env:USERPROFILE ".homedesk\hub.json"
  $hasPw = (Test-Path $cfg) -and ((Get-Content $cfg -Raw) -match "password_hash")
  if (-not $hasPw) {
    Write-Host "`nChoose the password you'll use to sign in from your phone/browser:" -ForegroundColor Yellow
    & $VPy $HubPy init
  }
  Register-HomeDeskTask "HomeDesk Hub" "`"$HubPy`" run --port $Port --log `"$Logs\hub.log`""
  try {
    New-NetFirewallRule -DisplayName "HomeDesk Hub" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private -ErrorAction Stop | Out-Null
  } catch { Write-Host "(Firewall rule not added - run as Administrator if other devices on your LAN can't reach port $Port)" }
}

if ($Role -in @("agent", "both")) {
  $acfg = Join-Path $env:USERPROFILE ".homedesk\agent.json"
  if (-not (Test-Path $acfg)) {
    if ($Role -eq "both") {
      $name = Read-Host "Name for this computer as shown on your phone [$env:COMPUTERNAME]"
      if (-not $name) { $name = $env:COMPUTERNAME }
      $out = & $VPy $HubPy add-device $name
      $token = ($out | Where-Object { $_ -match "^\s+\S+\.\S+$" } | Select-Object -First 1).Trim()
      & $VPy $AgentPy setup --hub "http://127.0.0.1:$Port" --token $token
    } else {
      Write-Host "`nOn the hub computer run:  python hub.py add-device `"$env:COMPUTERNAME`"  and paste the token below." -ForegroundColor Yellow
      & $VPy $AgentPy setup
    }
  }
  Register-HomeDeskTask "HomeDesk Agent" "`"$AgentPy`" --log `"$Logs\agent.log`""
}

Write-Host "`nDone. Logs: $Logs" -ForegroundColor Cyan
if ($Role -in @("hub", "both")) {
  Write-Host "Open http://localhost:$Port on this PC to test. For access from anywhere see README (Tailscale)."
  Write-Host "To register your MacBook:  `"$VPy`" `"$HubPy`" add-device `"MacBook`""
}
Write-Host "Tip: keep this PC awake and unlocked-capable: Settings > System > Power > Sleep = Never."
