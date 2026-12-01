param([string]$Python = '', [switch]$SetupOnly, [switch]$FakeBilling)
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
if (!(Test-Path -LiteralPath '.venv/Scripts/uv.exe')) {
    & $Python -m pip install 'uv==0.12.20'
    if ($LASTEXITCODE) { throw 'uv install failed' }
}
& '.venv/Scripts/uv.exe' sync --locked
if ($LASTEXITCODE) { throw 'Dependency sync failed' }
& npm.cmd --prefix apps/console ci --no-fund
if ($LASTEXITCODE) { throw 'Console dependency install failed' }
if (!(Test-Path -LiteralPath 'work/postgres/pgsql/bin/initdb.exe')) {
    Write-Host 'Downloading portable PostgreSQL from EDB (about 383 MB); no Windows service is installed.'
    & curl.exe --fail --location --silent --show-error 'https://get.enterprisedb.com/postgresql/postgresql-18.6-4-windows-x64-binaries.zip' --output 'work/postgresql.zip'
    if ($LASTEXITCODE) { throw 'PostgreSQL download failed' }
    $expected = '1df55002afe95b945d934c078b13e82c1603fa546731e511d068aa983b4ead28'
    if ((Get-FileHash -LiteralPath 'work/postgresql.zip' -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw 'PostgreSQL archive differs from the pinned development artifact; review upstream before updating this pin' }
    & $Python scripts/extract-postgres.py work/postgresql.zip
    if ($LASTEXITCODE) { throw 'PostgreSQL extraction failed' }
}
& $Python scripts/local.py init
if ($LASTEXITCODE) { throw 'Local initialization failed' }
if (!$SetupOnly) {
    if ($FakeBilling) { & $Python scripts/local.py up --fake-billing }
    else { & $Python scripts/local.py up }
}
