param(
    [switch]$SkipTests,
    [switch]$BuildInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Host "Creating Python virtual environment..."
    $SysPy = Get-Command python -ErrorAction SilentlyContinue
    if ($SysPy) {
        & $SysPy.Source -m venv ".venv"
    } else {
        throw "Python 3.11+ not found. Please install Python 3.12 first."
    }
}

Write-Host "Ensuring dependencies are installed..."
& $VenvPy -m pip install --upgrade pip
& $VenvPy -m pip install -r "requirements-dev.txt"

if (-not (Test-Path (Join-Path $RepoRoot "assets\app.ico")) -or -not (Test-Path (Join-Path $RepoRoot "assets\ringtone.wav"))) {
    Write-Host "Generating assets..."
    & $VenvPy "scripts\generate_assets.py"
}

Write-Host "Ensuring JioFiber B2BUA bridge binary is present and verified..."
& powershell -ExecutionPolicy Bypass -File "scripts\fetch_bridge.ps1"

if (-not $SkipTests) {
    Write-Host "Running automated tests..."
    & $VenvPy -m pytest -v
    if ($LASTEXITCODE -ne 0) {
        throw "Tests failed! Aborting build."
    }
}

Write-Host "Building standalone dist\JioCalls.exe with PyInstaller..."
$ArgsList = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--windowed",
    "--onefile",
    "--name", "JioCalls",
    "--icon", "assets\app.ico",
    "--paths", "src",
    "--add-data", "assets;assets",
    "--add-data", "third_party\bin\b2bua_msvc.exe;third_party\bin",
    "--collect-all", "customtkinter",
    "--collect-all", "sounddevice",
    "--hidden-import", "pystray._win32",
    "--hidden-import", "win32timezone",
    "--hidden-import", "win32crypt",
    "--hidden-import", "win32job",
    "--hidden-import", "win32gui",
    "--hidden-import", "win32event",
    "--hidden-import", "win32api",
    "--hidden-import", "win32con",
    "--hidden-import", "winerror",
    "--hidden-import", "xmltodict",
    "src\run_jiocalls.py"
)

& $VenvPy @ArgsList
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$ExeOut = Join-Path $RepoRoot "dist\JioCalls.exe"
$SizeMb = [Math]::Round((Get-Item $ExeOut).Length / 1MB, 1)
Write-Host "SUCCESS: Built $ExeOut ($SizeMb MB)"

if ($BuildInstaller) {
    $IsccCandidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )
    $Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Iscc) {
        $Cmd = Get-Command iscc -ErrorAction SilentlyContinue
        if ($Cmd) { $Iscc = $Cmd.Source }
    }
    if (-not $Iscc) {
        throw "Inno Setup compiler (ISCC.exe) not found."
    }
    Write-Host "Building one-click installer with $Iscc ..."
    & $Iscc "installer.iss"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup compilation failed."
    }
    $SetupOut = Join-Path $RepoRoot "installer_out\JioCallsSetup.exe"
    $SetupMb = [Math]::Round((Get-Item $SetupOut).Length / 1MB, 1)
    Write-Host "SUCCESS: Built $SetupOut ($SetupMb MB)"
}
