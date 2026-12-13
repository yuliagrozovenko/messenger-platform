# Shared by the Windows development launcher and the Python CI job.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$Python = (Resolve-Path '.venv/Scripts/python.exe').Path
New-Item -ItemType Directory -Path 'work' -Force | Out-Null
if (!(Test-Path -LiteralPath 'work/postgres/pgsql/bin/initdb.exe')) {
    $archive = Join-Path $root 'work/postgresql.zip'
    $download = !(Test-Path -LiteralPath $archive)
    if ($download) { $archive = Join-Path $root "work/postgresql-$([guid]::NewGuid()).zip" }
    try {
        if ($download) {
            Write-Host 'Downloading portable PostgreSQL from EDB (about 383 MB); no Windows service is installed.'
            & curl.exe --retry 3 --fail --location --silent --show-error 'https://get.enterprisedb.com/postgresql/postgresql-18.6-4-windows-x64-binaries.zip' --output $archive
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
