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
if (!(Test-Path -LiteralPath 'work/postgres/pgsql/bin/initdb.exe')) {
    $archive = Join-Path $root 'work/postgresql.zip'
    $download = !(Test-Path -LiteralPath $archive)
    if ($download) { $archive = Join-Path $root "work/postgresql-$([guid]::NewGuid()).zip" }
    try {
        if ($download) {
            Write-Host 'Downloading portable PostgreSQL from EDB (about 383 MB); no Windows service is installed.'
            & curl.exe --fail --location --silent --show-error 'https://get.enterprisedb.com/postgresql/postgresql-18.6-4-windows-x64-binaries.zip' --output $archive
            if ($LASTEXITCODE) { throw 'PostgreSQL download failed' }
        }
        $expected = '1df55002afe95b945d934c078b13e82c1603fa546731e511d068aa983b4ead28'
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw 'PostgreSQL archive differs from the pinned development artifact; review upstream before updating this pin' }
        & $Python scripts/extract-postgres.py $archive
        if ($LASTEXITCODE) { throw 'PostgreSQL extraction failed' }
    } finally {
        if ($download -and (Test-Path -LiteralPath $archive -PathType Leaf)) {
            Remove-Item -LiteralPath $archive
        }
    }
}
& $Python scripts/local.py init
if ($LASTEXITCODE) { throw 'Local initialization failed' }
if (!$SetupOnly) {
    if ($FakeBilling) { & $Python scripts/local.py up --fake-billing }
    else { & $Python scripts/local.py up }
}
