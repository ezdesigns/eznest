# Synthetic signature objects only; no certificates, accounts or trust stores are changed.
$ErrorActionPreference = 'Stop'
$verify = Join-Path (Split-Path -Parent $PSScriptRoot) 'installer/verify-signed-file.ps1'
$temp = Join-Path ([IO.Path]::GetTempPath()) ('eznest-signpath-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temp | Out-Null
$destination = Join-Path $temp 'publisher.txt'
$global:testSignPathStatus = 'Valid'
$global:testSignPathThumb = 'aa' * 20
$global:testSignPathSubject = 'CN=TEST ONLY'
function global:Get-AuthenticodeSignature {
  param($FilePath)
  $cert = [pscustomobject]@{ Thumbprint = $global:testSignPathThumb; Subject = $global:testSignPathSubject }
  $cert | Add-Member -MemberType ScriptMethod -Name GetCertHash -Value { param($Algorithm); return [byte[]](1..32 | ForEach-Object { 170 }) }
  [pscustomobject]@{ Status = $global:testSignPathStatus; SignerCertificate = $cert }
}
function Assert-Rejected([string]$Publisher) {
  $caught = $false
  try { & $verify -File 'synthetic.exe' -Publisher $Publisher -WritePublisher $destination } catch { $caught = $true }
  if (-not $caught) { throw 'An invalid signature or publisher was accepted.' }
  if (Test-Path -LiteralPath $destination) { throw 'A rejected signature wrote the publisher pin.' }
}
try {
  $pin = 'thumbprint=' + ('aa' * 20) + ';subject=CN=TEST ONLY'
  $global:testSignPathStatus = 'NotSigned'; Assert-Rejected $pin
  $global:testSignPathStatus = 'HashMismatch'; Assert-Rejected $pin
  $global:testSignPathStatus = 'Valid'
  Assert-Rejected ('thumbprint=' + ('bb' * 20) + ';subject=CN=TEST ONLY')
  Assert-Rejected ('thumbprint=' + ('aa' * 20) + ';subject=CN=OTHER TEST')
  Assert-Rejected 'thumbprint=abcd;subject=CN=TEST ONLY'
  & $verify -File 'synthetic.exe' -Publisher $pin -WritePublisher $destination
  if ((Get-Content -LiteralPath $destination -Raw) -ne ('aa' * 20)) { throw 'Verified publisher was not saved.' }
  & $verify -File 'synthetic.exe' -Publisher ('thumbprint=sha256:' + ('aa' * 32) + ';subject=CN=TEST ONLY')
  Write-Output 'Signature status, publisher identity, SHA-1/SHA-256 pins and rejected-write checks passed.'
} finally {
  Remove-Item Function:\Get-AuthenticodeSignature -ErrorAction SilentlyContinue
  if (Test-Path -LiteralPath $destination) { Remove-Item -LiteralPath $destination -Force }
  Remove-Item -LiteralPath $temp -Force
}
