$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$sandbox = Join-Path ([IO.Path]::GetTempPath()) ('eznest-script-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $sandbox | Out-Null
$global:eznestTestCalls = [Collections.Generic.List[string]]::new()
function Assert($value, $message) { if (-not $value) { throw $message } }
function global:Read-Host { throw 'Hidden setup must never ask for console input' }
# These mocks prevent the actual scripts from changing any account, ACL, task,
# firewall rule, or profile on the developer's PC or CI runner.
function global:schtasks.exe { $global:eznestTestCalls.Add('task ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }
function global:netsh.exe { $global:eznestTestCalls.Add('firewall ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }
function global:icacls.exe { $global:eznestTestCalls.Add('acl ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }
function global:Get-LocalUser { [pscustomobject]@{ SID = [pscustomobject]@{ Value = 'S-1-5-21-1234' }; Enabled = $true } }
function global:Remove-LocalUser { param($Name, $ErrorAction); $global:eznestTestCalls.Add("remove $Name"); if ($global:eznestTestFailRemove) { throw 'In use' } }
function global:Disable-LocalUser { param($Name, $ErrorAction); $global:eznestTestCalls.Add("disable $Name") }
function global:Get-CimInstance { @() }
function global:Get-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction); $null }
function global:Unregister-ScheduledTask { param($TaskName, $TaskPath, $Confirm); $global:eznestTestCalls.Add('unregister ' + $TaskName) }
function global:New-ScheduledTaskAction { param($Execute, $Argument); [pscustomobject]@{ Execute=$Execute; Arguments=$Argument } }
function global:New-ScheduledTaskTrigger { param([switch]$AtStartup); if (-not $AtStartup) { throw 'Expected startup trigger' }; 'startup' }
function global:New-ScheduledTaskSettingsSet {
  param([switch]$StartWhenAvailable, [switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries, $ExecutionTimeLimit)
  if ($ExecutionTimeLimit -ne [TimeSpan]::Zero) { throw 'Host must not stop after a fixed run duration' }
  'settings'
}
function global:Register-ScheduledTask {
  param($TaskName, $TaskPath, $Action, $Trigger, $Settings, $User, $Password, $RunLevel, [switch]$Force)
  if ($Password -ne 'TEST-ONLY-NOT-A-CREDENTIAL') { throw 'Unexpected test credential' }
  $global:eznestTestCalls.Add('register ' + $User + ' ' + $RunLevel + ' ' + $Action.Arguments)
  $global:eznestTestAction = $Action
}
function global:Start-ScheduledTask { param($TaskName, $TaskPath); $global:eznestTestCalls.Add('start ' + $TaskName) }
function global:Remove-CimInstance { throw 'Unexpected profile deletion' }
try {
    $env:EZ_NEST_HTTPS_PROMPT = '1'
    $credential = Join-Path $sandbox 'output-credential.bin'
    [IO.File]::WriteAllText($credential, 'synthetic-test-only')
    $source = Get-Content (Join-Path $root 'installer/install-shop.ps1') -Raw
    # Inject two system-boundary fakes after function definitions, leaving the
    # installer's argument parsing and orchestration unchanged.
    $fakes = @'
function Ensure-ServiceAccount([string]$Name) { $global:eznestTestCalls.Add("account $Name"); return 'TEST-ONLY-NOT-A-CREDENTIAL' }
function Grant-BatchLogon([string]$Account) { $global:eznestTestCalls.Add("batch $Account") }
'@
    $source = $source.Replace("`$ErrorActionPreference = 'Stop'", $fakes + "`n`$ErrorActionPreference = 'Stop'")
    $installer = [scriptblock]::Create($source)
    & $installer -DataDir $sandbox -App (Join-Path $sandbox 'eznest.exe') -StartAtBoot 1
    Assert (-not ($global:eznestTestCalls | Where-Object { $_ -match '^acl .*output-credential' })) 'Retry must leave the app-managed credential ACL alone.'
    Assert ([IO.File]::ReadAllText($credential) -eq 'synthetic-test-only') 'Retry must preserve credential bytes.'
    $shop = Get-Content (Join-Path $sandbox 'shop.json') -Raw | ConvertFrom-Json
    Assert (-not $shop.lan -and -not $shop.outputNetwork) 'Network defaults must be off.'
    Assert ($shop.updates -eq $true) 'New shop hosts check for signed updates.'
    $freshBeta = Join-Path $sandbox 'fresh-beta'
    & $installer -DataDir $freshBeta -App (Join-Path $sandbox 'eznest.exe') -StartAtBoot 1 -Updates 1 -ReleaseVersion '1.0.0-rc.11'
    $betaShop = Get-Content (Join-Path $freshBeta 'shop.json') -Raw | ConvertFrom-Json
    Assert ($betaShop.updates -and $betaShop.channel -eq 'test') 'New beta service hosts must receive preview notices.'
    Assert (-not $betaShop.lan -and -not $betaShop.outputNetwork) 'Release notices must not enable network or OUTPUT sharing.'
    Assert ($global:eznestTestCalls.Contains('account eznest-svc')) 'The limited service account must be used.'
    $task = $global:eznestTestCalls | Where-Object { $_ -match '^register ' }
    Assert ($task -match 'register eznest-svc Limited') 'Boot task must run with limited rights.'
    Assert ($global:eznestTestAction.Execute -eq (Join-Path $sandbox 'eznest.exe')) 'App path must remain separate from task arguments.'
    Assert ($task -notmatch '--lan') 'Default startup must not use LAN.'
    Assert ($global:eznestTestCalls.Contains('start eznest')) 'Fresh setup must start the limited task without waiting for reboot.'
    Assert (-not ($global:eznestTestCalls | Where-Object { $_ -match 'firewall.*add rule' })) 'Default install must not open firewall.'
    $before = Get-Content (Join-Path $sandbox 'shop.json') -Raw
    $global:eznestTestCalls.Clear()
    & $installer -DataDir $sandbox -App (Join-Path $sandbox 'eznest.exe') -Lan 1 -StartAtBoot 1
    Assert (($global:eznestTestCalls | Where-Object { $_ -match '^register ' }) -match '--lan') 'Explicit LAN must reach startup arguments.'
    $firewall = $global:eznestTestCalls | Where-Object { $_ -match 'firewall add rule' }
    Assert ($firewall -match 'profile=private' -and $firewall -match 'remoteip=localsubnet' -and $firewall -notmatch 'profile=public' -and $firewall -notmatch 'profile=any') 'Shop firewall must be private and limited to the local subnet by default.'
    Assert ($global:eznestTestCalls | Where-Object { $_ -match 'inheritance:r' -and $_ -match 'SYSTEM:\(OI\)\(CI\)F' -and $_ -match 'Administrators:\(OI\)\(CI\)F' -and $_ -match 'eznest-svc:\(OI\)\(CI\)M' }) 'Data directory must drop inherited permissions.'
    $global:eznestTestCalls.Clear()
    & $installer -DataDir $sandbox -App (Join-Path $sandbox 'eznest.exe') -Lan 1 -LanPeers '10.0.0.8,10.0.0.9' -StartAtBoot 1
    $peers = $global:eznestTestCalls | Where-Object { $_ -match 'firewall add rule' }
    Assert ($peers -match 'remoteip=10.0.0.8,10.0.0.9' -and $peers -match 'profile=private') 'Designer PC addresses must be the firewall remoteip.'
    $rejected = $false
    try { & $installer -DataDir $sandbox -App (Join-Path $sandbox 'eznest.exe') -Lan 1 -LanPeers 'not-an-ip' } catch { $rejected = $true }
    Assert $rejected 'A firewall address that is not an IPv4 address must be rejected.'
    $after = Get-Content (Join-Path $sandbox 'shop.json') -Raw | ConvertFrom-Json
    Assert ($after.lan -eq $true -and $after.outputNetwork -eq $false) 'Explicit LAN must preserve OUTPUT off.'
    $global:eznestTestCalls.Clear()
    $global:eznestTestFailRemove = $false
    & (Join-Path $root 'installer/uninstall-shop.ps1') -DataDir $sandbox
    Assert ($global:eznestTestCalls.Contains('remove eznest-svc')) 'Uninstall must remove the service account.'
    Assert (Test-Path -LiteralPath (Join-Path $sandbox 'shop.json')) 'Uninstall must preserve shop data.'
    $global:eznestTestFailRemove = $true
    & (Join-Path $root 'installer/uninstall-shop.ps1') -DataDir $sandbox
    Assert ($global:eznestTestCalls.Contains('disable eznest-svc')) 'A signed-in account must be disabled if removal fails.'
    Write-Output 'Shop script tests passed (system changes mocked).'
} finally {
    # Only this test's verified temporary directory is removed.
    $resolved = [IO.Path]::GetFullPath($sandbox)
    $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    if (-not $resolved.StartsWith($temp, [StringComparison]::OrdinalIgnoreCase) -or (Split-Path $resolved -Leaf) -notlike 'eznest-script-tests-*') { throw 'Unsafe test cleanup path' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

