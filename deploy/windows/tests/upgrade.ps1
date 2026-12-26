# Upgrade test: an older KAMRA install with a hotel set up in it is backed
# up, removed, replaced by the new installer, and the backup restored - the
# way a hotel PC moves to a new version (see the guide). Then the new
# version's own features are tried on the restored data.
#   upgrade.ps1 <old KAMRA-Setup.exe> <new KAMRA-Setup.exe>
param([string]$Old, [string]$New)
$ErrorActionPreference = "Stop"
function Step($m) { Write-Host "`n=== $m" }
function Wait-Exit($file, $argList, $minutes) {
  $p = Start-Process -FilePath $file -ArgumentList $argList -PassThru
  if (-not $p.WaitForExit($minutes * 60000)) { throw "$file timed out" }
  return $p.ExitCode
}
$B = "http://localhost:8780"
$exe = "$env:ProgramFiles\KAMRA\KAMRA.exe"
$oldPw = "Old-Admin-Pass-2026"
$newPw = "New-Admin-Pass-2027"
$hotel = "Al-Alamein Test Hotel"

function Login($usr, $pwd) {
  $s = $null
  $r = Invoke-WebRequest -UseBasicParsing -Method Post -ContentType "application/json" `
    -Body (@{usr=$usr; pwd=$pwd} | ConvertTo-Json) -SessionVariable s "$B/api/method/login"
  $page = Invoke-WebRequest -UseBasicParsing -WebSession $s "$B/kamra/"
  $csrf = [regex]::Match($page.Content, 'csrf_token = "([^"]+)"').Groups[1].Value
  return @{ s = $s; csrf = $csrf; body = $r.Content }
}
function Api($sess, $method, $body) {
  $r = Invoke-WebRequest -UseBasicParsing -Method Post -WebSession $sess.s -ContentType "application/json; charset=utf-8" `
    -Headers @{ "X-Frappe-CSRF-Token" = $sess.csrf } `
    -Body ([System.Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Depth 8))) "$B/api/method/$method"
  return ($r.Content | ConvertFrom-Json).message
}
function Count($sess, $doctype) {
  $r = Invoke-WebRequest -UseBasicParsing -WebSession $sess.s "$B/api/method/frappe.client.get_count?doctype=$([uri]::EscapeDataString($doctype))"
  return [int](($r.Content | ConvertFrom-Json).message)
}

Step "install the older version and set up a hotel"
$c = Wait-Exit $Old "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$env:TEMP\kamra-old.log`"" 30
if (-not (Test-Path $exe)) { throw "old KAMRA.exe not installed" }
$c = Wait-Exit $exe "--setup --quiet --admin-password $oldPw" 60
if ($c -ne 0) { throw "old setup failed ($c)" }
$a = Login "Administrator" $oldPw
function Version() {
  try { return (Invoke-WebRequest -UseBasicParsing "$B/api/method/kamra.public_api.site_info").Content } catch { return "?" }
}
Write-Host "old: $(Version)"
$p = Api $a "kamra.api.setup_property" @{ payload = @{
  property = @{ property_name = $hotel; city = "El Alamein"; country = "Egypt"; property_kind = "Hotel" }
  room_types = @(
    @{ code = "TWN"; name = "Twin"; base_price = 1200; adults = 2 },
    @{ code = "DBL"; name = "Double"; base_price = 1500; adults = 2 },
    @{ code = "QUN"; name = "Queen"; base_price = 2000; adults = 2 })
  rooms = @(
    @{ room_type_code = "TWN"; numbers = @("101", "102", "201") },
    @{ room_type_code = "DBL"; numbers = @("103", "202") },
    @{ room_type_code = "QUN"; numbers = @("301") })
} }
Write-Host "property: $($p.property)"
Api $a "kamra.staff.save_staff" @{ property = $p.property; email = "ahmed@example.com"; full_name = "Ahmed Tarek";
  roles = @("Front Desk", "Night Auditor"); job_title = "Front Office Manager" } | Out-Null
$before = @{ rooms = (Count $a "Room"); types = (Count $a "Room Type"); props = (Count $a "Property") }
Write-Host "before: $($before | ConvertTo-Json -Compress)"
if ($before.rooms -ne 6) { throw "expected 6 rooms, got $($before.rooms)" }

Step "back up, remove (with data), install the new version"
New-Item -ItemType Directory -Force C:\kamra-up | Out-Null
$c = Wait-Exit $exe "--backup C:\kamra-up --quiet" 30
if ($c -ne 0) { throw "backup failed ($c)" }
$bk = Get-ChildItem C:\kamra-up -Directory | Select-Object -First 1
Get-ChildItem $bk.FullName | Format-Table Name, Length
$c = Wait-Exit "$env:ProgramFiles\KAMRA\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /REMOVEDATA=1" 15
Start-Sleep 10
$c = Wait-Exit $New "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$env:TEMP\kamra-new.log`"" 30
$c = Wait-Exit $exe "--setup --quiet --admin-password $newPw" 60
if ($c -ne 0) { throw "new setup failed ($c)" }

Step "restore the older version's backup"
$c = Wait-Exit $exe "--restore `"$($bk.FullName)`" --quiet" 60
if ($c -ne 0) { throw "restore failed ($c)" }
Write-Host "new: $(Version)"
# the backup's own passwords come back with it
$a = Login "Administrator" $oldPw
$after = @{ rooms = (Count $a "Room"); types = (Count $a "Room Type"); props = (Count $a "Property") }
Write-Host "after: $($after | ConvertTo-Json -Compress)"
foreach ($k in "rooms", "types", "props") { if ($after[$k] -ne $before[$k]) { throw "$k changed: $($before[$k]) -> $($after[$k])" } }
$staff = Api $a "kamra.staff.list_staff" @{ property = $p.property }
$ahmed = $staff | Where-Object { $_.full_name -eq "Ahmed Tarek" }
if (-not $ahmed) { throw "staff member lost" }
Write-Host "staff kept: $($ahmed.full_name) $($ahmed.roles -join ', ')"

Step "new: temporary password for a restored staff member"
Api $a "kamra.staff.save_staff" @{ property = $p.property; email = $ahmed.user; full_name = "Ahmed Tarek";
  roles = $ahmed.roles; temp_password = "4821" } | Out-Null
$wrong = $false
try { Login "ahmed@example.com" "1111" | Out-Null; $wrong = $true } catch { }
if ($wrong) { throw "wrong temporary password accepted" }
$u = Login "ahmed@example.com" "4821"
$who = Api $u "kamra.api.whoami" @{}
if (-not $who.must_change_password) { throw "not asked to choose a password" }
$blocked = $false
try { Api $u "kamra.api.enabled_modules" @{ property = $p.property } | Out-Null }
catch { $blocked = "$($_.ErrorDetails.Message)" -match "Choose your own password" }
if (-not $blocked) { throw "other calls allowed before choosing a password" }
Api $u "kamra.temp_password.set_own_password" @{ new_password = "Ahmed-Desk-2027x" } | Out-Null
$again = $false
try { Login "ahmed@example.com" "4821" | Out-Null; $again = $true } catch { }
if ($again) { throw "temporary password worked twice" }
$u = Login "ahmed@example.com" "Ahmed-Desk-2027x"
$who = Api $u "kamra.api.whoami" @{}
if ($who.must_change_password) { throw "still asked to choose a password" }

Step "new: staff member with a username only"
$r = Api $a "kamra.staff.save_staff" @{ property = $p.property; username = "mona.h"; full_name = "Mona Hassan";
  roles = @("Front Desk"); temp_password = "7391" }
$m = Login "mona.h" "7391"
$who = Api $m "kamra.api.whoami" @{}
if (-not $who.must_change_password) { throw "username sign-in not asked to choose a password" }
Write-Host "`nUPGRADE TEST PASSED"
