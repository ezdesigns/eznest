# Upgrade and rollback acceptance, ONLY on a disposable GitHub-hosted Windows runner.
# Installs a pinned preview, seeds synthetic shop data, upgrades and rolls back.
# Never run on a shop PC.
param([ValidateSet('rc.11','rc.12')][string]$Preview='rc.11')
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
  throw 'This acceptance test is restricted to disposable GitHub-hosted runners. Never run on a shop PC.'
}
$root = Split-Path -Parent $PSScriptRoot
$app = Join-Path $env:ProgramFiles 'eznest'
$data = Join-Path $env:ProgramData 'eznest'
$publishedVersion = '1.0.0-rc.11'
$publishedHash = '3e52a84b169eec5b7548bc4a749313966f3e5d0eb090feefe3494e992fc8eaba'
if ($Preview -eq 'rc.12') {
  $publishedVersion = '1.0.0-rc.12'
  $publishedHash = 'f070127a07fd5201ac8cbccdb8c31a3e4377214b64deb53461f1e2b6f3563562'
}
$publishedUrl = "https://github.com/ezdesigns/eznest/releases/download/v$publishedVersion/eznest-setup.exe"
if ((Test-Path -LiteralPath $app) -or (Test-Path -LiteralPath $data) -or
    (Get-LocalUser -Name 'eznest-svc' -ErrorAction SilentlyContinue) -or
    (Get-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue)) {
  throw 'Runner is not clean; refusing to replace an existing shop installation.'
}
function Assert($value, $message) { if (-not $value) { throw $message } }
function Invoke-SystemCommand([string]$Command) {
  $work = Join-Path $env:RUNNER_TEMP ('eznest-sys-' + [guid]::NewGuid().ToString('n'))
  New-Item -ItemType Directory -Path $work | Out-Null
  $stdout = Join-Path $work 'stdout.txt'
  $stderr = Join-Path $work 'stderr.txt'
  $code = @"
`$ErrorActionPreference = 'Stop'
`$env:GITHUB_ACTIONS = 'true'
`$env:RUNNER_ENVIRONMENT = 'github-hosted'
try {
  & {
$Command
  } | Out-File -LiteralPath '$stdout' -Encoding utf8 -Width 4096
  exit 0
} catch {
  `$_ | Out-File -LiteralPath '$stderr' -Encoding utf8
  exit 1
}
"@
  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))
  & icacls.exe $work /grant '*S-1-5-18:(OI)(CI)M' 'Users:(OI)(CI)M' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the SYSTEM acceptance helper.' }
  $task = 'eznest-sys-' + [guid]::NewGuid().ToString('n').Substring(0, 12)
  $shell = (Get-Process -Id $PID).Path
  $action = New-ScheduledTaskAction -Execute $shell -Argument "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
  $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
  Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Force | Out-Null
  try {
    Start-ScheduledTask -TaskName $task
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    $result = 267011
    do {
      Start-Sleep -Milliseconds 400
      $state = (Get-ScheduledTask -TaskName $task).State
      $result = (Get-ScheduledTaskInfo -TaskName $task).LastTaskResult
      if ($state -ne 'Running' -and $state -ne 'Queued' -and $result -ne 267009 -and $result -ne 267011) { break }
    } while ([DateTime]::UtcNow -lt $deadline)
    $stillRunning = (Get-ScheduledTask -TaskName $task).State -eq 'Running'
    if ($stillRunning -or $result -ne 0) {
      $detail = if (Test-Path -LiteralPath $stderr) { Get-Content -LiteralPath $stderr -Raw } else { '' }
      throw "Could not read the locked shop file as SYSTEM (result $result). $detail"
    }
  } finally {
    Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
  }
  if (Test-Path -LiteralPath $stdout) { return (Get-Content -LiteralPath $stdout -Raw) }
  return ''
}
function Read-LockedFile([string]$Path) {
  return Invoke-SystemCommand "Get-Content -LiteralPath '$Path' -Raw"
}
function Write-LockedFile([string]$Path, [string]$Text) {
  $src = Join-Path $env:RUNNER_TEMP ('eznest-marker-' + [guid]::NewGuid().ToString('n') + '.txt')
  [IO.File]::WriteAllText($src, $Text)
  & icacls.exe $src /grant '*S-1-5-18:(R)' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not grant SYSTEM read on the acceptance marker.' }
  Invoke-SystemCommand "Copy-Item -LiteralPath '$src' -Destination '$Path' -Force" | Out-Null
}
function Install-Setup([string]$Setup, [string]$LogName, [string]$Extra) {
  $log = Join-Path $env:RUNNER_TEMP $LogName
  $arguments = @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-',("/LOG=`"$log`""))
  if ($Extra) { $arguments += $Extra }
  $process = Start-Process -FilePath $Setup -ArgumentList $arguments -WindowStyle Hidden -PassThru
  if (-not $process.WaitForExit(180000)) { throw "Installer timed out: $LogName" }
  Get-Content -LiteralPath $log -Tail 20
  Assert ($process.ExitCode -eq 0) "Installer failed ($($process.ExitCode)): $LogName"
}
function Start-InstalledShop([string]$Version) {
  Enable-ScheduledTask -TaskName eznest | Out-Null
  Start-ScheduledTask -TaskName eznest
  Assert (Wait-ShopHealthy $Version (Join-Path $app 'eznest.exe') 120) "Installed $Version did not start as eznest-svc."
}
$candidate = Join-Path $root 'installer\Output\eznest-setup.exe'
Assert (Test-Path -LiteralPath $candidate) 'Candidate installer is missing.'
$candidateVersion = (Get-Content (Join-Path $root 'version.json') -Raw | ConvertFrom-Json).version
Assert ($candidateVersion -ne $publishedVersion) 'Candidate must differ from the published preview.'
$published = Join-Path $env:RUNNER_TEMP 'eznest-setup-previous.exe'
Invoke-WebRequest -Uri $publishedUrl -OutFile $published -UseBasicParsing
$actualPublished = (Get-FileHash -LiteralPath $published -Algorithm SHA256).Hash.ToLower()
Assert ($actualPublished -eq $publishedHash) "Published $Preview installer hash mismatch: $actualPublished"
. (Join-Path $root 'installer/update-shop.ps1')
try {
  Install-Setup $published 'eznest-upgrade-previous-fresh.log' '/TASKS="startatboot"'
  Assert (Wait-ShopHealthy $publishedVersion (Join-Path $app 'eznest.exe') 120) 'Published preview did not start as eznest-svc.'
  $shopFile = Join-Path $data 'shop.json'
  $savedShop = (Read-LockedFile $shopFile | ConvertFrom-Json)
  $savedShop.updates = $false
  $savedShop.channel = 'stable'
  Write-LockedFile $shopFile ($savedShop | ConvertTo-Json)
  Stop-ShopTask
  $fixture = Join-Path $PSScriptRoot 'installed_shop_fixture.py'
  $python = (Get-Command python).Source
  $evidence = Join-Path $data 'acceptance-fixture.json'
  Invoke-SystemCommand "& '$python' '$fixture' seed '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Could not seed synthetic shop' }" | Out-Null
  $beforeShop = (Read-LockedFile $shopFile | ConvertFrom-Json)
  Assert (-not $beforeShop.updates) 'Upgrade fixture must start with update checks off.'
  Install-Setup $candidate 'eznest-upgrade-candidate.log' '/EZUPDATE=1'
  # A maintenance install replaces files. The limited task stays stopped until it is started again.
  Start-InstalledShop $candidateVersion
  $afterShop = (Read-LockedFile $shopFile | ConvertFrom-Json)
  Assert (-not $afterShop.updates) 'Upgrade turned update checks back on.'
  Assert ($afterShop.channel -eq 'stable') 'Upgrade changed the saved update channel.'
  Assert (-not $afterShop.lan -and -not $afterShop.outputNetwork) 'Upgrade enabled LAN or OUTPUT network sharing.'
  Invoke-SystemCommand "& '$python' '$fixture' check '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Upgrade changed shop membership, stock, saved jobs, privacy choices or nest count' }" | Out-Null
  $remembered = Read-LockedFile $evidence | ConvertFrom-Json
  $response = Invoke-WebRequest 'http://127.0.0.1:8765/api/session' -Headers @{Cookie=('eznest_member=' + $remembered.token)} -TimeoutSec 5
  Assert (($response.Headers['Set-Cookie'] -join ';').Contains('eznest_member=' + $remembered.token)) 'Upgraded host did not accept the original browser sign-in.'
  Stop-ShopTask
  Install-Setup $published 'eznest-rollback-previous.log' '/EZUPDATE=1'
  Start-InstalledShop $publishedVersion
  $rolledShop = (Read-LockedFile $shopFile | ConvertFrom-Json)
  Assert (-not $rolledShop.updates) 'Rollback turned update checks back on.'
  Assert ($rolledShop.channel -eq 'stable') 'Rollback changed the saved update channel.'
  Invoke-SystemCommand "& '$python' '$fixture' check '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Rollback changed shop membership, stock, saved jobs, privacy choices or nest count' }" | Out-Null
  Write-Output "Published $Preview upgrade to $candidateVersion and rollback to $Preview preserved shop membership, inventory, saved jobs, privacy choices and nest count."
} finally {
  $remaining = Get-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue
  if ($remaining) { Stop-ShopTask }
}
