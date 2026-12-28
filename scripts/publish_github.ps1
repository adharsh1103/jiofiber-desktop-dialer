param(
    [string]$RepoName = "jiofiber-desktop-dialer",
    [switch]$CreateRelease
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$GitExe = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $GitExe) { $GitExe = "$env:LOCALAPPDATA\Programs\MinGit\cmd\git.exe" }
$GhExe = (Get-Command gh -ErrorAction SilentlyContinue).Source
if (-not $GhExe) { $GhExe = "$env:LOCALAPPDATA\Programs\gh\bin\gh.exe" }

if (-not (Test-Path $GitExe)) { throw "git.exe not found." }
if (-not (Test-Path $GhExe)) { throw "gh.exe not found." }

# Ensure portable Git and gh are on PATH for gh repo create --push
$GitDir = Split-Path -Parent $GitExe
$GhDir = Split-Path -Parent $GhExe
$env:PATH = "$GitDir;$GhDir;$env:PATH"

# Ensure authenticated with GitHub
& $GhExe auth status 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Opening GitHub browser/device login..."
    & $GhExe auth login --hostname github.com --git-protocol https --web
    if ($LASTEXITCODE -ne 0) { throw "GitHub login cancelled or failed." }
}

# Create private repo and push
& $GhExe repo create $RepoName --private --source=. --remote=origin --push
if ($LASTEXITCODE -ne 0) {
    throw "Could not create/push private repo '$RepoName'."
}

Write-Host "SUCCESS: Private GitHub repo created and pushed!"
& $GhExe repo view --json visibility,url

if ($CreateRelease) {
    $Assets = @()
    foreach ($f in @("installer_out\JioCallsSetup.exe", "dist\JioCalls.exe")) {
        if (Test-Path $f) { $Assets += $f }
    }
    if ($Assets.Count -gt 0) {
        Write-Host "Creating v1.0.0 release with installer assets..."
        & $GhExe release create "v1.0.0" @Assets --title "JioCalls v1.0.0" --notes "Initial release: JioCalls Windows desktop softphone for JioFiber Wi-Fi calling."
    }
}
