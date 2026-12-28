param(
    [string]$Version = "v1.4.0",
    [string]$ExpectedSha256 = "46E183AC411B1B5BA18F55946C9DEF1246AC4561E9C0DCFE70B7E223484F7C22"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$OutDir = Join-Path $RepoRoot "third_party\bin"
$OutFile = Join-Path $OutDir "b2bua_msvc.exe"
$Url = "https://github.com/sidhantjohnaind/sipserver/releases/download/$Version/b2bua_msvc.exe"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (Test-Path $OutFile) {
    $CurrentHash = (Get-FileHash -Path $OutFile -Algorithm SHA256).Hash
    if ($CurrentHash -eq $ExpectedSha256) {
        Write-Host "b2bua_msvc.exe already present and verified ($CurrentHash)."
        exit 0
    }
    Write-Host "Existing binary hash mismatch; re-downloading..."
}

Write-Host "Downloading JioFiber B2BUA bridge ($Version) from $Url ..."
Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing

$ActualHash = (Get-FileHash -Path $OutFile -Algorithm SHA256).Hash
if ($ExpectedSha256 -and ($ActualHash -ne $ExpectedSha256)) {
    Remove-Item -Force $OutFile -ErrorAction SilentlyContinue
    throw "SHA-256 verification failed! Expected $ExpectedSha256, got $ActualHash"
}

Write-Host "Verified b2bua_msvc.exe ($ActualHash)."
