# Real system changes, ONLY on a disposable GitHub-hosted Windows runner.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
  throw 'This acceptance test is restricted to disposable GitHub-hosted runners. Never run on a shop PC.'
}
$root = Split-Path -Parent $PSScriptRoot
$app = Join-Path $env:ProgramFiles 'eznest'
$data = Join-Path $env:ProgramData 'eznest'
$startup = Join-Path ([Environment]::GetFolderPath('CommonStartup')) 'Ez Nest.lnk'
if ((Test-Path -LiteralPath $app) -or (Test-Path -LiteralPath $data) -or
    (Get-LocalUser -Name 'eznest-svc' -ErrorAction SilentlyContinue) -or
    (Get-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue)) {
  throw 'Runner is not clean; refusing to replace an existing shop installation.'
}
function Assert($value, $message) { if (-not $value) { throw $message } }
function Invoke-SystemCommand([string]$Command) {
  # shop.json is limited to SYSTEM, Administrators, and eznest-svc. The runner
  # token cannot use the Administrators entry, so read and write through SYSTEM.
  $work = Join-Path $env:RUNNER_TEMP ('eznest-sys-' + [guid]::NewGuid().ToString('n'))
  New-Item -ItemType Directory -Path $work | Out-Null
  $stdout = Join-Path $work 'stdout.txt'
  $stderr = Join-Path $work 'stderr.txt'
  $code = @"
`$ErrorActionPreference = 'Stop'
# Scheduled tasks do not inherit the Actions runner's process environment.
# The outer script has already required these exact disposable-runner values.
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
      # 267009 is still running. 267011 has not started yet.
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
function Get-LockedHash([string]$Path) {
  return (Invoke-SystemCommand "(Get-FileHash -LiteralPath '$Path' -Algorithm SHA256).Hash").Trim()
}
function Write-LockedFile([string]$Path, [string]$Text) {
  $src = Join-Path $env:RUNNER_TEMP ('eznest-marker-' + [guid]::NewGuid().ToString('n') + '.txt')
  [IO.File]::WriteAllText($src, $Text)
  & icacls.exe $src /grant '*S-1-5-18:(R)' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not grant SYSTEM read on the acceptance marker.' }
  Invoke-SystemCommand "Copy-Item -LiteralPath '$src' -Destination '$Path' -Force" | Out-Null
}
function Get-LockedAcl([string]$Path) {
  # icacls omits ACE lines when stdout is a pipe. /save writes SDDL as SYSTEM,
  # using SY / BA or the account SID, and the runner never opens shop.json.
  $work = Join-Path $env:RUNNER_TEMP ('eznest-acl-' + [guid]::NewGuid().ToString('n'))
  New-Item -ItemType Directory -Path $work | Out-Null
  & icacls.exe $work /grant '*S-1-5-18:(OI)(CI)M' 'Users:(OI)(CI)M' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the ACL save folder.' }
  $save = Join-Path $work 'shop.acl'
  return Invoke-SystemCommand "& icacls.exe '$Path' /save '$save' /Q; if (`$LASTEXITCODE -ne 0) { throw 'icacls /save could not read the shop ACL' }; Get-Content -LiteralPath '$save' -Raw -Encoding Unicode"
}
function Assert-LockedShopAcl([string]$Text, [string]$ServiceSid) {
  $Text = ($Text -replace "`0", '').Trim()
  $dacl = [regex]::Match($Text, 'D:[^\r\n]*').Value
  Assert ($dacl) "Shop data ACL was not saved as SDDL.`n$Text"
  $accounts = New-Object System.Collections.Generic.List[string]
  foreach ($ace in [regex]::Matches($dacl, '\((?:[^;]*;){5}([^)]*)\)')) {
    if ($ace.Groups[1].Value) { [void]$accounts.Add($ace.Groups[1].Value.Trim()) }
  }
  Assert ($accounts.Count -gt 0) "Shop data ACL had no entries.`n$Text"
  $system = $false
  $admins = $false
  $service = $false
  $serviceKey = $ServiceSid.ToUpperInvariant()
  foreach ($account in $accounts) {
    $name = $account.ToUpperInvariant()
    if ($name -in @('SY', 'S-1-5-18') -or $name.EndsWith('\SYSTEM')) { $system = $true; continue }
    if ($name -in @('BA', 'S-1-5-32-544') -or $name.EndsWith('\ADMINISTRATORS')) { $admins = $true; continue }
    if ($name -eq $serviceKey -or $name.EndsWith('\EZNEST-SVC')) { $service = $true; continue }
    throw "Shop data ACL grants $account, which is not SYSTEM, Administrators, or eznest-svc.`n$Text"
  }
  Assert ($system -and $admins -and $service) "Shop data ACL is missing SYSTEM, Administrators, or eznest-svc.`n$Text"
}
$setup = Join-Path $root 'installer\Output\eznest-setup.exe'
$setupLog = Join-Path $env:RUNNER_TEMP 'eznest-acceptance-install.log'
$install = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-','/TASKS="startatboot,startatlogin"',('/LOG="' + $setupLog + '"') -WindowStyle Hidden -PassThru
if (-not $install.WaitForExit(180000)) { throw 'Fresh installation timed out.' }
Get-Content -LiteralPath $setupLog -Tail 55
Assert ($install.ExitCode -eq 0) 'Fresh installer failed.'
Assert (-not (Test-Path -LiteralPath $startup)) 'Service host received a duplicate sign-in launcher.'
$shopFile = Join-Path $data 'shop.json'
Assert (Test-Path -LiteralPath $shopFile) 'Fresh install did not write shop.json.'
$serviceSid = (Get-LocalUser -Name 'eznest-svc').SID.Value
$acl = Get-LockedAcl $shopFile
Write-Output $acl
Assert-LockedShopAcl $acl $serviceSid
Write-Output (Read-LockedFile $shopFile)
try {
  $task = Get-ScheduledTask -TaskName eznest -ErrorAction Stop
  . (Join-Path $root 'installer/update-shop.ps1')
  Assert-ShopTask $task (Join-Path $app 'eznest.exe') $data
  Assert ($task.Actions[0].Arguments -notmatch '--lan') 'Fresh install enabled LAN.'
  $version = (Get-Content (Join-Path $root 'version.json') -Raw | ConvertFrom-Json).version
  Assert (Wait-ShopHealthy $version (Join-Path $app 'eznest.exe') 120) 'Installed server did not start as eznest-svc.'
  $savedShop = (Read-LockedFile $shopFile | ConvertFrom-Json)
  $counterChoice = Join-Path $app 'counter-sharing-default'
  Assert ((Get-Content -LiteralPath $counterChoice -Raw).Trim() -eq '0') 'Installer did not preserve the unchecked public counter choice.'
  Assert (-not $savedShop.lan -and -not $savedShop.outputNetwork -and -not $savedShop.updates) 'Fresh setup must leave release notices off, and must not enable sharing.'
  $expectedChannel = if ($version -match '-(rc|beta|alpha)\.') { 'test' } else { 'stable' }
  Assert ($savedShop.channel -eq $expectedChannel) 'Release notices must follow the installed release channel.'
  # An operator can opt out. The maintenance install below must preserve it.
  $savedShop.updates = $false
  $savedShop.channel = 'stable'
  Write-LockedFile $shopFile ($savedShop | ConvertTo-Json)
  $listeners = Get-NetTCPConnection -LocalPort 8765 -State Listen
  Assert (@($listeners | Where-Object LocalAddress -ne '127.0.0.1').Count -eq 0) 'Server opened a non-loopback listener.'
  $page = Invoke-WebRequest 'http://127.0.0.1:8765/web'
  Assert ($page.Content.Contains('id="files"') -and $page.Content.Contains('id="material"') -and $page.Content.Contains('id="export"')) 'Employee interface was not packaged.'
  $marker = Join-Path $data 'acceptance-marker.txt'
  Write-LockedFile $marker 'synthetic retained shop data'
  $beforeShop = Get-LockedHash $shopFile
  $beforeTask = Export-ScheduledTask -TaskName eznest
  Invoke-LocalApi '/api/shutdown' @{} | Out-Null
  Stop-ShopTask
  $fixture = Join-Path $PSScriptRoot 'installed_shop_fixture.py'
  $python = (Get-Command python).Source
  $evidence = Join-Path $data 'acceptance-fixture.json'
  Invoke-SystemCommand "& '$python' '$fixture' seed '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Could not seed synthetic shop' }" | Out-Null
  $reinstallLog = Join-Path $env:RUNNER_TEMP 'eznest-acceptance-reinstall.log'
  # Same-build maintenance install tests the existing-install path, not signed
  # version upgrade/rollback. Different task options must not reset the shop.
  $reinstall = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-','/EZUPDATE=1','/TASKS="startatboot,lan"',('/LOG="' + $reinstallLog + '"') -WindowStyle Hidden -PassThru
  if (-not $reinstall.WaitForExit(180000)) { throw 'Maintenance installation timed out.' }
  Get-Content -LiteralPath $reinstallLog -Tail 15
  Assert ($reinstall.ExitCode -eq 0) 'Existing-install detection failed.'
  Assert (-not (Test-Path -LiteralPath $startup)) 'Host update created a second startup method.'
  Assert ((Get-LockedHash $shopFile) -eq $beforeShop) 'Maintenance install reset shop settings.'
  Assert ((Get-Content -LiteralPath $counterChoice -Raw).Trim() -eq '0') 'Maintenance install reset the public counter opt-out.'
  Enable-ScheduledTask -TaskName eznest | Out-Null
  Assert ((Export-ScheduledTask -TaskName eznest) -eq $beforeTask) 'Maintenance install changed the limited startup task.'
  Start-ScheduledTask -TaskName eznest
  Assert (Wait-ShopHealthy $version (Join-Path $app 'eznest.exe') 120) 'Maintenance installation did not restart.'
  Invoke-SystemCommand "& '$python' '$fixture' check '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Shop identity, membership, stock or draft changed during update' }" | Out-Null
  $remembered = Read-LockedFile $evidence | ConvertFrom-Json
  $response = Invoke-WebRequest 'http://127.0.0.1:8765/api/session' -Headers @{Cookie=('eznest_member=' + $remembered.token)} -TimeoutSec 5
  Assert (($response.Headers['Set-Cookie'] -join ';').Contains('eznest_member=' + $remembered.token)) 'Updated host did not accept the original browser sign-in.'
  $uninstall = Start-Process -FilePath (Join-Path $app 'unins000.exe') -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART' -WindowStyle Hidden -PassThru
  if (-not $uninstall.WaitForExit(120000)) { throw 'Uninstall timed out.' }
  Assert ($uninstall.ExitCode -eq 0) 'Uninstall failed.'
  Assert (-not (Get-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue)) 'Uninstall left the startup task.'
  $account = Get-LocalUser -Name eznest-svc -ErrorAction SilentlyContinue
  Assert ($null -eq $account -or -not $account.Enabled) 'Uninstall left an enabled service account.'
  Assert ((Read-LockedFile $marker).Trim() -eq 'synthetic retained shop data') 'Uninstall removed shop data.'
  Invoke-SystemCommand "& '$python' '$fixture' check '$data' '$evidence'; if (`$LASTEXITCODE -ne 0) { throw 'Uninstall removed saved shop data' }" | Out-Null
  Write-Output 'Actual fresh install, limited service startup, loopback UI, maintenance reinstall/settings retention, and uninstall/data retention passed.'
} finally {
  # The hosted runner is destroyed after this job. Never recursively delete app/data here.
  $remaining = Get-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue
  if ($remaining) { Stop-ScheduledTask -TaskName eznest -ErrorAction SilentlyContinue }
}

