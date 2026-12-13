param([string]$Python = '', [switch]$SetupOnly, [switch]$FakeBilling, [switch]$WithMedia)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
if (!$Python) {
    $bundled = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
    if (Test-Path -LiteralPath '.venv/Scripts/python.exe') { $Python = (Resolve-Path '.venv/Scripts/python.exe').Path }
    elseif (Test-Path -LiteralPath $bundled) { $Python = $bundled }
    else { $Python = (Get-Command python -ErrorAction Stop).Source }
}
& $Python -c 'import sys; assert (3,12) <= sys.version_info < (3,14), "Python 3.12 or 3.13 required"'
if ($LASTEXITCODE) { throw 'Python version check failed' }
New-Item -ItemType Directory -Path 'work' -Force | Out-Null
if (!(Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
    & $Python -m venv .venv
    if ($LASTEXITCODE) { throw 'venv failed' }
}
$Python = (Resolve-Path '.venv/Scripts/python.exe').Path
# An environment created by uv sync need not contain pip. Keep the bootstrap tool
# outside the project environment so an exact sync cannot uninstall the running uv.
$uvVersion = '0.12.20'
$uv = Join-Path $root "work/uv-$uvVersion/Scripts/uv.exe"
if (!(Test-Path -LiteralPath $uv)) {
    $installed = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($installed -and ((& $installed.Source --version) -split ' ')[1] -eq $uvVersion) {
        $uv = $installed.Source
    } else {
        & $Python -m venv "work/uv-$uvVersion"
        if ($LASTEXITCODE) { throw 'uv bootstrap environment failed' }
        & "work/uv-$uvVersion/Scripts/python.exe" -m pip install "uv==$uvVersion"
        if ($LASTEXITCODE) { throw 'uv install failed' }
    }
}
$syncArgs = @('sync', '--locked', '--python', $Python)
if ($WithMedia) { $syncArgs += @('--extra', 'media') }
$previousEnvironment = $env:UV_PROJECT_ENVIRONMENT
try {
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $root '.venv'
    & $uv @syncArgs
    if ($LASTEXITCODE) { throw 'Dependency sync failed' }
} finally {
    $env:UV_PROJECT_ENVIRONMENT = $previousEnvironment
}
& npm.cmd --prefix apps/console ci --no-fund
if ($LASTEXITCODE) { throw 'Console dependency install failed' }
& "$PSScriptRoot/setup-postgres.ps1"
if (!$SetupOnly) {
    if ($FakeBilling) { & $Python scripts/local.py up --fake-billing }
    else { & $Python scripts/local.py up }
}
