<#
  HomeDesk for Windows 10/11: installs, updates or removes it.

  Most people should simply use HomeDesk-Setup.exe, which runs this script:
      https://github.com/EigenLayerovich/HomeDesk/releases/latest

  From a copy of the source code:
      powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
      powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Uninstall

  Program:  C:\Program Files\HomeDesk (with its own Python; nothing else on the PC is touched)
  Settings: %USERPROFILE%\.homedesk        Logs: %LOCALAPPDATA%\HomeDesk\logs
  The hub and the agent start when you sign in (Task Scheduler) and restart if they stop.
#>
param(
  [ValidateSet("", "agent", "hub", "both")] [string]$Role = "",
  [int]$Port = 8765,
  [string]$AnswersFile = "",     # from HomeDesk-Setup.exe; one per line: role, name, password, connection code
  [switch]$Uninstall
)
$ErrorActionPreference = "Stop"
if ($PSVersionTable.PSEdition -ne "Core") {
  # Started from PowerShell 7, Windows PowerShell inherits a module path that hides its own commands.
  $env:PSModulePath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules"
}
$ProgressPreference = "SilentlyContinue"
$Src = Split-Path -Parent $PSScriptRoot
$App = Join-Path $env:ProgramFiles "HomeDesk"
$Code = Join-Path $App "app"
$Venv = Join-Path $App "venv"
$OldApp = Join-Path $env:LOCALAPPDATA "HomeDesk"      # where versions before 1.1 lived; still holds the logs
$Logs = Join-Path $OldApp "logs"
$Settings = Join-Path $env:USERPROFILE ".homedesk"
$UvVersion = "0.14.0"
$UvSha256 = "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Write-Host "Administrator rights are needed. Please confirm the Windows prompt; setup continues in a new window."
  $again = @("-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Port", $Port)
  if ($Role) { $again += @("-Role", $Role) }
  if ($Uninstall) { $again += "-Uninstall" }
  Start-Process powershell -Verb RunAs -ArgumentList $again
  exit
}

function Invoke-Checked([string]$What, [scriptblock]$Command) {
  & $Command
  if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
}

# Stop what is running, or its files can't be replaced and the old version keeps running.
function Stop-HomeDesk {
  foreach ($n in @("HomeDesk Hub", "HomeDesk Agent")) {
    if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $n }
  }
  Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -and ($_.CommandLine.Contains($Code) -or $_.CommandLine.Contains((Join-Path $OldApp "app"))) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Seconds 1
}

if ($Uninstall) {
  Stop-HomeDesk
  foreach ($n in @("HomeDesk Hub", "HomeDesk Agent")) {
    if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $n -Confirm:$false }
  }
  Remove-NetFirewallRule -DisplayName "HomeDesk Hub" -ErrorAction SilentlyContinue
  foreach ($d in @($Code, $Venv, (Join-Path $App "python"))) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
  Write-Host "HomeDesk was removed. Your settings ($Settings) and synced files were kept."
  exit 0
}

# -- What to install -------------------------------------------------------------------
$hubConfig = Join-Path $Settings "hub.json"
$agentConfig = Join-Path $Settings "agent.json"
$isHub = (Test-Path $hubConfig) -and ((Get-Content $hubConfig -Raw) -match "password_hash")
$isAgent = Test-Path $agentConfig
$name = ""; $password = ""; $connection = ""
if ($AnswersFile) {
  $a = @(Get-Content $AnswersFile -Encoding UTF8) + @("", "", "", "")
  Remove-Item $AnswersFile -Force
  $Role, $name, $password, $connection = $a[0..3]
}
if (-not $Role) {
  if ($isHub -and $isAgent) { $Role = "both" }                 # an update: keep what is there
  elseif ($isHub) { $Role = "hub" }
  elseif ($isAgent) { $Role = "agent" }
  else {
    Write-Host "What is this computer?"
    Write-Host "  1  My always-on computer at home (the others and your phone connect to it)"
    Write-Host "  2  Another computer (I have a connection code)"
    $Role = if ((Read-Host "1 or 2") -eq "2") { "agent" } else { "both" }
  }
}
$withHub = $Role -in @("hub", "both")
$withAgent = $Role -in @("agent", "both")

Write-Host "== HomeDesk setup ($Role) =="
New-Item -ItemType Directory -Force -Path $App, $Logs, $Settings | Out-Null
Stop-HomeDesk
Write-Host "Copying the program"
if (Test-Path $Code) { Remove-Item -Recurse -Force $Code }
New-Item -ItemType Directory -Force -Path $Code | Out-Null
foreach ($part in @("agent", "hub", "web", "constraints.txt")) { Copy-Item -Recurse (Join-Path $Src $part) $Code }

# -- Python, just for HomeDesk ------------------------------------------------------------
$work = Join-Path ([IO.Path]::GetTempPath()) ("homedesk-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
try {
  Write-Host "Downloading Python and components (a few minutes the first time)"
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  $zip = Join-Path $work "uv.zip"
  Invoke-WebRequest -UseBasicParsing -OutFile $zip `
    "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
  if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $UvSha256) { throw "The download was damaged. Please try again." }
  Expand-Archive $zip $work
  $uv = Join-Path $work "uv.exe"
  $env:UV_PYTHON_INSTALL_DIR = Join-Path $App "python"
  $env:UV_CACHE_DIR = Join-Path $work "cache"
  $env:UV_NO_CONFIG = "1"
  $env:UV_NO_PROGRESS = "1"
  $env:UV_LINK_MODE = "copy"
  $VPy = Join-Path $Venv "Scripts\python.exe"
  if (-not (Test-Path $VPy)) {
    Invoke-Checked "Setting up Python" { & $uv venv --managed-python --python cpython-3.12-windows-x86_64 $Venv }
  }
  $limits = Join-Path $Code "constraints.txt"
  if ($withHub) { Invoke-Checked "Installing the hub" { & $uv pip install --python $VPy -c $limits -r (Join-Path $Code "hub\requirements.txt") } }
  if ($withAgent) {
    Invoke-Checked "Installing the agent" { & $uv pip install --python $VPy -c $limits -r (Join-Path $Code "agent\requirements.txt") }
    & $uv pip install --python $VPy -c $limits -r (Join-Path $Code "agent\requirements-media.txt")
    if ($LASTEXITCODE -ne 0) { Write-Host "Sound and smooth video could not be installed. Everything else works." }
  }
} finally {
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
foreach ($d in @("app", "venv")) {
  $p = Join-Path $OldApp $d
  if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}

# -- Settings ----------------------------------------------------------------------------------
$HubPy = Join-Path $Code "hub\hub.py"
$AgentPy = Join-Path $Code "agent\agent.py"
if ($withHub -and -not $isHub) {
  if (-not $password) { Write-Host "`nChoose the password you'll use to sign in from your phone and browser:" }
  else { $env:HOMEDESK_PASSWORD = $password }
  try { Invoke-Checked "Saving the password" { & $VPy $HubPy init } } finally { $env:HOMEDESK_PASSWORD = $null }
}
if ($withAgent -and -not $isAgent) {
  if ($withHub) {
    if (-not $name -and -not $AnswersFile) { $name = Read-Host "Name for this computer as shown on your phone [$env:COMPUTERNAME]" }
    if (-not $name) { $name = $env:COMPUTERNAME }
    $token = (& $VPy $HubPy add-device $name | Where-Object { $_ -match "^\s+\S+\.\S+$" } | Select-Object -First 1)
    if (-not $token) { throw "This computer could not be registered." }
    Invoke-Checked "Connecting this computer" { & $VPy $AgentPy setup --hub "http://127.0.0.1:$Port" --token $token.Trim() }
  } else {
    if ($connection) { $env:HOMEDESK_CODE = $connection }
    else { Write-Host "`nOpen HomeDesk on your phone, tap 'Add or remove a computer', create a code and paste it here." }
    try { Invoke-Checked "The connection code" { & $VPy $AgentPy setup } } finally { $env:HOMEDESK_CODE = $null }
  }
}

# -- Start now and at every sign-in ----------------------------------------------------------------
function Register-HomeDeskTask($Name, $Arguments, $Level) {
  $user = "$env:USERDOMAIN\$env:USERNAME"
  $action = New-ScheduledTaskAction -Execute (Join-Path $Venv "Scripts\pythonw.exe") -Argument $Arguments -WorkingDirectory $Code
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
  Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction SilentlyContinue
  Register-ScheduledTask -TaskName $Name -Action $action -Settings $settings `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) `
    -Principal (New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel $Level) | Out-Null
  Start-ScheduledTask -TaskName $Name
  Write-Host "$Name started"
}
if ($withHub) {
  # The hub talks to the network, so it runs without administrator rights.
  Register-HomeDeskTask "HomeDesk Hub" "`"$HubPy`" run --port $Port --log `"$Logs\hub.log`"" "Limited"
  Remove-NetFirewallRule -DisplayName "HomeDesk Hub" -ErrorAction SilentlyContinue
  New-NetFirewallRule -DisplayName "HomeDesk Hub" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private | Out-Null
  $up = $false
  foreach ($i in 1..40) {
    try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$Port/api/me" | Out-Null; $up = $true; break }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if (-not $up) { throw "The hub didn't start. Is another program using port $Port? Details: $Logs\hub.log" }
}
if ($withAgent) {
  # The agent needs administrator rights to control windows like Task Manager or installers.
  Register-HomeDeskTask "HomeDesk Agent" "`"$AgentPy`" --log `"$Logs\agent.log`"" "Highest"
}

Write-Host "`nDone."
if ($withHub) {
  Write-Host "Open http://localhost:$Port on this PC. It explains how to connect your phone."
  Write-Host "Tip: keep this PC awake (Settings > System > Power > Sleep: Never)."
}
exit 0
