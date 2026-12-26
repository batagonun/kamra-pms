# KAMRA installer helper (runs elevated, hidden).
# Turns on the Windows parts KAMRA needs and installs WSL from the bundled
# package when this PC has no modern WSL. Writes "reboot" to the result file
# when Windows must restart before KAMRA can start.
param(
  [string]$WslMsi = "",
  [string]$ResultFile = "$env:TEMP\kamra-prepare.txt"
)
$ErrorActionPreference = "Continue"
$log = Join-Path $env:ProgramData "KAMRA\prepare.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
function Log($m) { Add-Content -Path $log -Value ("{0:u} {1}" -f (Get-Date), $m) }

$reboot = $false
foreach ($name in @("Microsoft-Windows-Subsystem-Linux", "VirtualMachinePlatform")) {
  try {
    $f = Get-WindowsOptionalFeature -Online -FeatureName $name -ErrorAction Stop
    Log "$name state: $($f.State)"
    if ($f.State -ne "Enabled") {
      $r = Enable-WindowsOptionalFeature -Online -FeatureName $name -All -NoRestart -ErrorAction Stop
      Log "$name enabled, restart needed: $($r.RestartNeeded)"
      if ($r.RestartNeeded) { $reboot = $true }
    }
  } catch {
    Log "${name}: $($_.Exception.Message)"
  }
}

# Modern WSL (the package from Microsoft, not the old built-in one) answers --version.
$modern = $false
try {
  $p = Start-Process -FilePath "$env:SystemRoot\System32\wsl.exe" -ArgumentList "--version" -NoNewWindow -Wait -PassThru -RedirectStandardOutput "$env:TEMP\kamra-wslver.txt" -ErrorAction Stop
  $modern = ($p.ExitCode -eq 0)
} catch { }
Log "modern WSL present: $modern"

if (-not $modern -and $WslMsi -and (Test-Path $WslMsi)) {
  Log "installing $WslMsi"
  $p = Start-Process -FilePath "msiexec.exe" -ArgumentList "/i `"$WslMsi`" /quiet /norestart /l*v `"$env:ProgramData\KAMRA\wsl-msi.log`"" -Wait -PassThru
  Log "msiexec exit: $($p.ExitCode)"
  if ($p.ExitCode -eq 3010) { $reboot = $true }
}

if ($reboot) { Set-Content -Path $ResultFile -Value "reboot" } else { Set-Content -Path $ResultFile -Value "ok" }
exit 0
