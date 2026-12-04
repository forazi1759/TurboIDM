<#
.SYNOPSIS
  Creates a free local self-signed Code Signing Certificate for "MD. ZIHAD"
  and digitally signs TurboIDM.exe / TurboIDM-Setup.exe / TurboIDM-Portable.exe!

.NOTES
  - On YOUR PC (and any PC that imports MD_ZIHAD_CodeSign.cer into Trusted Root),
    Windows "Open File - Security Warning" will display:  Publisher: MD. ZIHAD
  - To show "Publisher: MD. ZIHAD" automatically on OTHER people's PCs worldwide
    without importing a certificate, sign with a publicly trusted CA certificate
    (e.g. SignPath.io Free Open-Source, Certum Open Source, or Azure Trusted Signing)
    and set GitHub Secrets: CODESIGN_CERT_BASE64 + CODESIGN_CERT_PASSWORD.
#>

param(
    [string]$SubjectName = "CN=MD. ZIHAD"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

Write-Host "[1/4] Checking for existing Code Signing Certificate ($SubjectName)..." -ForegroundColor Cyan
$cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -eq $SubjectName } | Select-Object -First 1

if (-not $cert) {
    Write-Host "[1/4] Creating new self-signed Code Signing Certificate for '$SubjectName'..." -ForegroundColor Yellow
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject $SubjectName `
        -FriendlyName "MD. ZIHAD Code Signing" `
        -KeyAlgorithm RSA `
        -KeyLength 2048 `
        -CertStoreLocation "Cert:\CurrentUser\My" `
        -NotAfter (Get-Date).AddYears(5)
}

Write-Host "[2/4] Trusting certificate on this PC (CurrentUser Root + TrustedPublisher)..." -ForegroundColor Cyan
$cerPath = Join-Path $PSScriptRoot "MD_ZIHAD_CodeSign.cer"
Export-Certificate -Cert $cert -FilePath $cerPath -Force | Out-Null
Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\CurrentUser\Root" | Out-Null
Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\CurrentUser\TrustedPublisher" | Out-Null

Write-Host "[3/4] Signing built TurboIDM executables..." -ForegroundColor Cyan
$targets = @(
    (Join-Path $Root "dist\TurboIDM\TurboIDM.exe"),
    (Join-Path $Root "dist\TurboIDM-Portable.exe"),
    (Join-Path $Root "dist\installer\TurboIDM-Setup.exe")
)

$signedAny = $false
foreach ($exe in $targets) {
    if (Test-Path $exe) {
        Set-AuthenticodeSignature -FilePath $exe -Certificate $cert -HashAlgorithm SHA256 -TimestampServer "http://timestamp.digicert.com" | Out-Null
        Write-Host "  [SIGNED] $exe -> Publisher: MD. ZIHAD" -ForegroundColor Green
        $signedAny = $true
    }
}

if (-not $signedAny) {
    Write-Host "No .exe files found in dist\ yet. Run 'python build_exe.py --both' first!" -ForegroundColor Yellow
} else {
    Write-Host "[4/4] Done! Right-click any signed .exe -> Properties -> Digital Signatures to see 'MD. ZIHAD'." -ForegroundColor Green
}
