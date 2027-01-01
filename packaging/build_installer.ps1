<#
.SYNOPSIS
  Build the frozen The Agency app (PyInstaller onedir) and, when Inno Setup
  is available, compile dist-installer\Setup_TheAgency_v<version>.exe.

.DESCRIPTION
  Outputs (under <repo>\dist-installer\):
    Agency\Agency.exe (+ _internal\)   frozen onedir app (64-bit)
    Setup_TheAgency_v<version>.exe          Inno Setup installer (if ISCC found)

  No secret is ever packaged: the frozen app ships a .env *template* with an
  empty API key; first run prompts/writes the key under
  %LOCALAPPDATA%\TheAgency\.env.

.PARAMETER Console
  Build a console-enabled Agency.exe (debug; default is windowed).

.PARAMETER SkipInstaller
  Build only the frozen folder; do not invoke Inno Setup.

.PARAMETER VcRedistPath
  Path to vc_redist.x64.exe to bundle into the installer (also auto-detected
  at packaging\vendor\vc_redist.x64.exe). If absent at Inno compile time the
  installer builds anyway WITHOUT the redist and prints a warning.
  Download: https://aka.ms/vs/17/release/vc_redist.x64.exe

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1
#>
[CmdletBinding()]
param(
    [switch]$Console,
    [switch]$SkipInstaller,
    [string]$VcRedistPath
)

$ErrorActionPreference = 'Stop'

$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$DistInstaller = Join-Path $Root 'dist-installer'
$FrozenDir = Join-Path $DistInstaller 'Agency'
$WorkDir = Join-Path $PSScriptRoot 'build'

$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
}
Write-Host "Python: $Python"
& $Python -c "import PyInstaller" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'PyInstaller not found in venv; installing (uv preferred, pip fallback)...'
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv pip install --python $Python pyinstaller
        if ($LASTEXITCODE -ne 0) { throw 'uv pip install pyinstaller failed' }
    } else {
        & $Python -m ensurepip --upgrade | Out-Null
        & $Python -m pip install pyinstaller
        if ($LASTEXITCODE -ne 0) { throw 'pip install pyinstaller failed' }
    }
}

# Optional VC++ redist: stage it where AgencySetup.iss looks for it.
$VendorDir = Join-Path $PSScriptRoot 'vendor'
if ($VcRedistPath) {
    New-Item -ItemType Directory -Path $VendorDir -Force | Out-Null
    Copy-Item -LiteralPath $VcRedistPath -Destination (Join-Path $VendorDir 'vc_redist.x64.exe') -Force
    Write-Host "Staged VC++ redist from $VcRedistPath"
}
if (-not (Test-Path -LiteralPath (Join-Path $VendorDir 'vc_redist.x64.exe'))) {
    Write-Warning 'vc_redist.x64.exe not present (packaging\vendor\); installer will be built without it. Download from https://aka.ms/vs/17/release/vc_redist.x64.exe and re-run, or accept the target-machine prerequisite.'
}

# Clean previous frozen build (only our own output paths).
foreach ($target in @($FrozenDir, $WorkDir)) {
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}
New-Item -ItemType Directory -Path $DistInstaller -Force | Out-Null

$env:AGENCY_CONSOLE = if ($Console) { '1' } else { '0' }
Write-Host "Building frozen app (console=$($env:AGENCY_CONSOLE))..."
& $Python -m PyInstaller --noconfirm --clean `
    --workpath $WorkDir `
    --distpath $DistInstaller `
    (Join-Path $PSScriptRoot 'Agency.spec')
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
if (-not (Test-Path -LiteralPath (Join-Path $FrozenDir 'Agency.exe'))) {
    throw "Expected $FrozenDir\Agency.exe was not produced"
}

# Slim: drop caches/debug symbols (KEEP *.dist-info METADATA/entry_points).
Get-ChildItem -LiteralPath $FrozenDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force
Get-ChildItem -LiteralPath $FrozenDir -Recurse -File -Filter '*.pdb' -ErrorAction SilentlyContinue |
    Remove-Item -Force

$frozenBytes = (Get-ChildItem -LiteralPath $FrozenDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host ("Frozen app: {0} ({1:N1} MB)" -f $FrozenDir, ($frozenBytes / 1MB))

if ($SkipInstaller) {
    Write-Host 'Skipping Inno Setup (-SkipInstaller). Frozen folder is ready.'
    return
}

$isccCandidates = @(
    (Get-Command iscc -ErrorAction SilentlyContinue).Source,
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
$iscc = $isccCandidates | Select-Object -First 1

if (-not $iscc) {
    Write-Warning 'Inno Setup (ISCC.exe) not found. Frozen folder built successfully, but NO installer was produced. Install Inno Setup 6 (winget install --id JRSoftware.InnoSetup -e) and re-run, or compile packaging\AgencySetup.iss manually.'
    return
}

Write-Host "Compiling installer with $iscc ..."
& $iscc (Join-Path $PSScriptRoot 'AgencySetup.iss')
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compile failed with exit code $LASTEXITCODE" }

$version = (Get-Item -LiteralPath (Join-Path $FrozenDir 'Agency.exe')).VersionInfo.ProductVersion
$setupExe = Join-Path $DistInstaller "Setup_TheAgency_v$version.exe"
if (Test-Path -LiteralPath $setupExe) {
    $setupBytes = (Get-Item -LiteralPath $setupExe).Length
    Write-Host ("Installer: {0} ({1:N1} MB)" -f $setupExe, ($setupBytes / 1MB))
} else {
    throw "Installer compile reported success but $setupExe is missing"
}
