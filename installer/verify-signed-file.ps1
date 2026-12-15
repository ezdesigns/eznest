# Verify only. This script never reads or installs a private key.
param(
  [Parameter(Mandatory=$true)][string]$File,
  [Parameter(Mandatory=$true)][string]$Publisher,
  [string]$WritePublisher = ''
)
$ErrorActionPreference = 'Stop'
$expected = $Publisher
if ([string]::IsNullOrWhiteSpace($expected) -or $expected -notmatch '^thumbprint=(?:(?<algo>sha1|sha256):)?(?<thumb>[0-9A-Fa-f]+);subject=(?<subject>.+)$') {
  throw "The Windows signing publisher is not configured."
}
$algo = $Matches['algo']
$thumb = $Matches['thumb']
$subject = $Matches['subject'].Trim()
if ([string]::IsNullOrWhiteSpace($subject) -or $subject -match '[\r\n]') {
  throw "The Windows signing publisher is not configured."
}
$useSha256 = $false
if ($algo -eq 'sha256' -or ([string]::IsNullOrEmpty($algo) -and $thumb.Length -eq 64)) {
  if ($thumb.Length -ne 64) { throw "The Windows signing publisher is not configured." }
  $useSha256 = $true
} elseif ($algo -eq 'sha1' -or ([string]::IsNullOrEmpty($algo) -and $thumb.Length -eq 40)) {
  if ($thumb.Length -ne 40) { throw "The Windows signing publisher is not configured." }
} else {
  throw "The Windows signing publisher is not configured."
}
$sig = Get-AuthenticodeSignature -FilePath $File
Write-Output "Signature status: $($sig.Status)"
if ($sig.Status -ne 'Valid' -or -not $sig.SignerCertificate) {
  throw "Release builds require a code-signed eznest-setup.exe (status: $($sig.Status))."
}
if ($useSha256) {
  $hash = $sig.SignerCertificate.GetCertHash([System.Security.Cryptography.HashAlgorithmName]::SHA256)
  $actualThumb = ([System.BitConverter]::ToString($hash)).Replace('-', '').ToLower()
} else {
  $actualThumb = $sig.SignerCertificate.Thumbprint.ToLower()
}
$actualSubject = $sig.SignerCertificate.Subject
$compact = { param($value) return ([string]$value -replace '\s', '') }
if ($actualThumb.ToLower() -ne $thumb.ToLower() -or (& $compact $actualSubject) -ne (& $compact $subject)) {
  throw "The installer signature does not match the pinned publisher."
}

if ($WritePublisher) {
  [IO.File]::WriteAllText($WritePublisher, $sig.SignerCertificate.Thumbprint.ToLower())
}
