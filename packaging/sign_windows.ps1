# Authenticode-sign the desktop executable. CI runs it only when the secrets exist.
#   WINDOWS_CERT_PFX       base64 of the code-signing certificate (.pfx with private key)
#   WINDOWS_CERT_PASSWORD  its password
# usage: pwsh packaging/sign_windows.ps1 dist/desktop/top-op/top-op.exe
param([Parameter(Mandatory = $true)][string]$Path)
$ErrorActionPreference = 'Stop'
if (-not $env:WINDOWS_CERT_PFX) { throw 'WINDOWS_CERT_PFX is not set' }
$tmp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
$pfx = Join-Path $tmp 'topop-cert.pfx'
[IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String($env:WINDOWS_CERT_PFX))
try {
    $signtool = Get-ChildItem 'C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe' |
        Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $signtool) { throw 'signtool.exe not found (install the Windows SDK)' }
    & $signtool.FullName sign /f $pfx /p $env:WINDOWS_CERT_PASSWORD /fd sha256 `
        /tr http://timestamp.digicert.com /td sha256 /d 'top-op' $Path
    if ($LASTEXITCODE -ne 0) { throw "signtool sign failed ($LASTEXITCODE)" }
    & $signtool.FullName verify /pa /v $Path
    if ($LASTEXITCODE -ne 0) { throw "signtool verify failed ($LASTEXITCODE)" }
} finally {
    Remove-Item $pfx -ErrorAction SilentlyContinue
}
