#Requires -Version 5.1
<#
.SYNOPSIS
    Supervised start/pause for the private pilot stack (API :8000, Butler :8001, Pilot :47110).

.DESCRIPTION
    Thin glue around `python -m agency.ops.supervisor`. The Python helper owns
    the supervised logic that is unit-tested: bounded restarts with
    exponential backoff on unexpected exit, size/date log rotation, and the
    stop-marker pause control. This wrapper only validates the loopback bind
    host, builds the per-service command spec, and forwards. Ctrl+C in this
    window also stops the stack (the supervisor terminates its children).

    Logs and state default to %LOCALAPPDATA%\TheAgency\logs\stack (or
    $env:TEMP\TheAgency\logs\stack when LOCALAPPDATA is unset); pass -LogDir
    for a production location.

.PARAMETER Stop
    Request a clean pause/shutdown of a running stack and wait up to
    -StopWaitSeconds for it to exit. This is the operator pause control.

.PARAMETER ApiTokensPath
    Existing owner-issued token registry for API and Butler. If omitted,
    the current AGENCY_API_TOKENS setting is preserved.

.PARAMETER OwnerBoard
    Enable the local owner discussion board without enabling Forge submissions.

.PARAMETER Telegram
    Supervise the verified Telegram poller. For owner stacks, a telegram.enabled
    file beside the token registry enables this by default. Use -Telegram:$false to opt out.

.PARAMETER BindHost
    Must be loopback (127.0.0.1, ::1 or localhost); anything else is refused.

.EXAMPLE
    .\scripts\start_stack.ps1 -DataDir C:\pilot-data -ConfigPath C:\pilot-data\owner.json

.EXAMPLE
    .\scripts\start_stack.ps1 -Stop
#>
[CmdletBinding(DefaultParameterSetName = 'Start')]
param(
    [string]$BindHost = '127.0.0.1',
    [int]$ApiPort = 8000,
    [int]$ButlerPort = 8001,
    [int]$PilotPort = 47110,
    [string]$DataDir = '',
    [string]$ConfigPath = '',
    [string]$LogDir = '',
    [string]$StateDir = '',
    [string]$PythonExe = '',
    [string]$ApiTokensPath = '',
    [switch]$OwnerBoard,
    [switch]$Telegram,
    [int]$MaxRestarts = 5,
    [int]$MaxLogMB = 10,
    [int]$MaxLogFiles = 7,
    [switch]$Stop,
    [int]$StopWaitSeconds = 30
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot

# Loopback-only bind (mirrors agency.core.loopback; each service validates too).
$loopbackHosts = @('127.0.0.1', '::1', 'localhost', '[::1]')
if ($loopbackHosts -notcontains $BindHost) {
    throw "refusing non-loopback bind host '$BindHost': loopback only (127.0.0.1, ::1, localhost)"
}

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $venvPython = Join-Path $RepoRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPython) {
        $PythonExe = $venvPython
    }
    elseif ($env:VIRTUAL_ENV) {
        $PythonExe = Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe'
    }
    else {
        $PythonExe = 'python'
    }
}

if ([string]::IsNullOrWhiteSpace($LogDir)) {
    $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:TEMP }
    $LogDir = Join-Path $base 'TheAgency\logs\stack'
}
if ([string]::IsNullOrWhiteSpace($StateDir)) {
    $StateDir = Join-Path $LogDir 'state'
}

# Make the checkout importable without an installed package.
$env:PYTHONPATH = Join-Path $RepoRoot 'src'
if ([string]::IsNullOrWhiteSpace($env:AGENCY_IDE_REPOS)) {
    $ideRepo = $RepoRoot
    $commonDir = (& git -C $RepoRoot rev-parse --git-common-dir 2>$null)
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($commonDir)) {
        $resolvedCommon = if ([System.IO.Path]::IsPathRooted($commonDir.Trim())) {
            $commonDir.Trim()
        } else {
            Join-Path $RepoRoot $commonDir.Trim()
        }
        $primary = Split-Path -Parent (Resolve-Path -LiteralPath $resolvedCommon).Path
        if (Test-Path -LiteralPath $primary -PathType Container) {
            $ideRepo = $primary
        }
    }
    $env:AGENCY_IDE_REPOS = $ideRepo
}

if ($Stop) {
    & $PythonExe -m agency.ops.supervisor stop --state-dir $StateDir --wait-seconds $StopWaitSeconds
    exit $LASTEXITCODE
}

if ([string]::IsNullOrWhiteSpace($DataDir)) { throw '-DataDir is required to start the stack' }
if ([string]::IsNullOrWhiteSpace($ConfigPath)) { throw '-ConfigPath is required to start the stack' }
if (-not (Test-Path -LiteralPath $DataDir -PathType Container)) {
    throw "data directory not found: $DataDir"
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "owner config not found: $ConfigPath"
}
$DataDir = (Resolve-Path -LiteralPath $DataDir).Path
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path

New-Item -ItemType Directory -Force -Path $LogDir, $StateDir | Out-Null

if (-not [string]::IsNullOrWhiteSpace($ApiTokensPath)) {
    if (-not (Test-Path -LiteralPath $ApiTokensPath -PathType Leaf)) {
        throw 'API token registry not found'
    }
    $env:AGENCY_API_TOKENS = (Resolve-Path -LiteralPath $ApiTokensPath).Path
    & $PythonExe -c "from agency.api.auth import TokenRegistry; TokenRegistry.from_env()"
    if ($LASTEXITCODE -ne 0) { throw 'Invalid API token registry' }
}
if ($OwnerBoard) {
    $env:AGENCY_BOARD_ENABLED = '1'
    $env:AGENCY_BOARD_FORGE = '0'
}

if ($OwnerBoard -and $ApiTokensPath) {
    $zenMarker = Join-Path (Split-Path -Parent $env:AGENCY_API_TOKENS) 'zenllm.enabled'
    if (Test-Path -LiteralPath $zenMarker -PathType Leaf) {
        $env:AGENCY_ZENLLM_FREE = '1'
    }
}

# Only the private installed stack picks up its adjacent worker configuration.
if ($OwnerBoard -and $ApiTokensPath -and -not $env:AGENCY_BUTLER_WORKERS) {
    $workerConfig = Join-Path (Split-Path -Parent $env:AGENCY_API_TOKENS) 'butler-workers.json'
    if (Test-Path -LiteralPath $workerConfig -PathType Leaf) {
        $env:AGENCY_BUTLER_WORKERS = $workerConfig
    }
}

$services = @(
    [ordered]@{
        name    = 'api'
        command = @($PythonExe, '-m', 'uvicorn', 'agency.api.server:app',
            '--host', $BindHost, '--port', "$ApiPort")
    }
    [ordered]@{
        name    = 'butler'
        command = @($PythonExe, '-m', 'uvicorn', 'agency.butler.server:app',
            '--host', $BindHost, '--port', "$ButlerPort")
    }
    [ordered]@{
        name    = 'pilot'
        command = @($PythonExe, '-m', 'agency.prototype.pilot_launcher',
            '--config', $ConfigPath, '--data-dir', $DataDir,
            '--host', $BindHost, '--port', "$PilotPort")
    }
)

if ($OwnerBoard -and $ApiTokensPath -and -not $PSBoundParameters.ContainsKey('Telegram')) {
    $marker = Join-Path (Split-Path -Parent $env:AGENCY_API_TOKENS) 'telegram.enabled'
    $Telegram = Test-Path -LiteralPath $marker -PathType Leaf
}
if ($Telegram) {
    if (-not $env:AGENCY_API_TOKENS) { throw 'Telegram requires the Butler token registry' }
    $gatewayHost = if ($BindHost -eq '::1') { '[::1]' } else { $BindHost }
    $env:AGENCY_STACK_BUTLER_URL = "http://${gatewayHost}:$ButlerPort"
    $env:AGENCY_STACK_REGISTRY = (Resolve-Path -LiteralPath $env:AGENCY_API_TOKENS).Path
    $launcher = Join-Path $RepoRoot 'scripts/run_telegram_bot.py'
    & $PythonExe $launcher --stack --check
    if ($LASTEXITCODE -ne 0) { throw 'Telegram preflight failed' }
    $services += [ordered]@{
        name = 'telegram'
        command = @($PythonExe, '-X', 'utf8', '-u', $launcher, '--stack')
    }
}

$services += [ordered]@{
    name = 'watchdog'
    command = @($PythonExe, '-m', 'agency.ops.watchdog', $BindHost, "$ApiPort", "$ButlerPort",
        "$PilotPort", $DataDir, $StateDir)
}

# Migrated owner installs keep operational data outside versioned checkouts.
$storageMarker = Join-Path (Split-Path -Parent $DataDir) 'central-storage.enabled'
if ((Split-Path -Leaf $DataDir) -eq 'pilot' -and (Test-Path -LiteralPath $storageMarker -PathType Leaf)) {
    $storage = Join-Path $RepoRoot 'scripts/stack_storage.py'
    foreach ($service in $services) {
        if ($service.name -in @('api', 'butler')) {
            $port = if ($service.name -eq 'api') { $ApiPort } else { $ButlerPort }
            $service.command = @($PythonExe, $storage, $DataDir, $service.name,
                '--host', $BindHost, '--port', "$port")
        } elseif ($service.name -eq 'telegram') {
            $service.command = @($PythonExe, '-X', 'utf8', '-u', $storage, $DataDir, 'telegram', '--stack')
        }
    }
}

$specPath = Join-Path $StateDir 'services.json'
[System.IO.File]::WriteAllText($specPath, (ConvertTo-Json -InputObject $services -Depth 5))

Write-Output "supervised stack: logs=$LogDir state=$StateDir bind=${BindHost}:$ApiPort/$ButlerPort/$PilotPort"
Write-Output "pause: .\scripts\start_stack.ps1 -Stop    (or Ctrl+C in this window)"

& $PythonExe -m agency.ops.supervisor run --spec $specPath --log-dir $LogDir --state-dir $StateDir `
    --max-restarts $MaxRestarts --max-log-bytes ($MaxLogMB * 1MB) --max-log-files $MaxLogFiles
exit $LASTEXITCODE
