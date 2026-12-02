<#
.SYNOPSIS
    Create a portable PostgreSQL custom-format (.dump) backup of the CampusMind database.

.DESCRIPTION
    Uses pg_dump inside the running Docker Compose 'postgres' container to capture all
    tables, records, pgvector extensions, vector embeddings, and indexes without exposing
    secrets or duplicating storage PDFs. Never overwrites existing backup files unless -Force
    is explicitly provided.

.EXAMPLE
    .\scripts\backup-db.ps1

.EXAMPLE
    .\scripts\backup-db.ps1 -OutputPath .\backups\campusmind_pre_share.dump
#>
[CmdletBinding()]
param(
    [string]$OutputPath = "",
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
    function Get-EnvConfigValue {
        param(
            [string]$EnvFilePath,
            [string]$Key,
            [string]$DefaultValue
        )
        if (Test-Path $EnvFilePath) {
            $pattern = "^\s*" + [regex]::Escape($Key) + "\s*=\s*(.+?)\s*$"
            foreach ($line in Get-Content $EnvFilePath) {
                if ($line -match "^\s*#" -or [string]::IsNullOrWhiteSpace($line)) {
                    continue
                }
                if ($line -match $pattern) {
                    $val = $Matches[1].Trim().Trim('"').Trim("'")
                    if (-not [string]::IsNullOrWhiteSpace($val)) {
                        return $val
                    }
                }
            }
        }
        return $DefaultValue
    }

    $envFile = Join-Path $ProjectRoot ".env"
    $pgUser = Get-EnvConfigValue -EnvFilePath $envFile -Key "POSTGRES_USER" -DefaultValue "campusmind"
    $pgDb = Get-EnvConfigValue -EnvFilePath $envFile -Key "POSTGRES_DB" -DefaultValue "campusmind"

    $backupsDir = Join-Path $ProjectRoot "backups"
    if (-not (Test-Path $backupsDir)) {
        New-Item -ItemType Directory -Path $backupsDir | Out-Null
    }

    if ([string]::IsNullOrWhiteSpace($OutputPath)) {
        $timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
        $resolvedOutput = Join-Path $backupsDir ("campusmind_backup_{0}.dump" -f $timestamp)
    } else {
        if ([System.IO.Path]::IsPathRooted($OutputPath)) {
            $resolvedOutput = $OutputPath
        } else {
            $resolvedOutput = Join-Path $ProjectRoot $OutputPath
        }
        $parentDir = Split-Path -Parent $resolvedOutput
        if (-not [string]::IsNullOrWhiteSpace($parentDir) -and -not (Test-Path $parentDir)) {
            New-Item -ItemType Directory -Path $parentDir | Out-Null
        }
    }

    if ((Test-Path $resolvedOutput) -and (-not $Force)) {
        throw "Backup file already exists at '$resolvedOutput'. Refusing to overwrite automatically. Use a different filename or pass -Force."
    }

    $postgresContainerId = (& docker compose ps -q postgres 2>$null | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($postgresContainerId)) {
        throw "Docker Compose service 'postgres' is not running. Start it first with: docker compose up -d postgres"
    }

    $containerTempDump = "/tmp/campusmind_backup_{0}.dump" -f ([guid]::NewGuid().ToString("N"))

    Write-Host "Creating PostgreSQL custom-format backup of database '$pgDb'..." -ForegroundColor Cyan
    & docker compose exec -T postgres pg_dump `
        -U $pgUser `
        -d $pgDb `
        --format=custom `
        --compress=6 `
        --no-owner `
        --no-privileges `
        --file=$containerTempDump

    if ($LASTEXITCODE -ne 0) {
        throw "pg_dump failed inside postgres container (exit code $LASTEXITCODE)."
    }

    try {
        # Verify archive table-of-contents inside the container before copying out
        $tocOutput = & docker compose exec -T postgres pg_restore --list $containerTempDump 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw "Backup verification with 'pg_restore --list' failed."
        }

        $tocText = ($tocOutput | Out-String)
        $hasVectorExt = $tocText -match "EXTENSION\s+-\s+vector"
        $hasDocChunks = $tocText -match "TABLE DATA\s+public\s+document_chunks"
        if (-not $hasVectorExt -or -not $hasDocChunks) {
            throw "Backup archive is missing expected pgvector extension or document_chunks table data."
        }

        if ((Test-Path $resolvedOutput) -and $Force) {
            Remove-Item -Path $resolvedOutput -Force
        }

        & docker compose cp ("postgres:{0}" -f $containerTempDump) $resolvedOutput
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to copy backup archive from postgres container to '$resolvedOutput'."
        }
    }
    finally {
        & docker compose exec -T postgres rm -f $containerTempDump | Out-Null
    }

    if (-not (Test-Path $resolvedOutput)) {
        throw "Expected backup file was not created at '$resolvedOutput'."
    }

    # Verify PostgreSQL custom dump magic header ("PGDMP") on host file
    $fs = [System.IO.File]::OpenRead($resolvedOutput)
    try {
        $headerBytes = New-Object byte[] 5
        $bytesRead = $fs.Read($headerBytes, 0, 5)
        $magic = [System.Text.Encoding]::ASCII.GetString($headerBytes, 0, $bytesRead)
        if ($magic -ne "PGDMP") {
            throw "Backup file '$resolvedOutput' failed PGDMP header verification."
        }
    }
    finally {
        $fs.Dispose()
    }

    $fileInfo = Get-Item $resolvedOutput
    $sizeMb = [Math]::Round($fileInfo.Length / 1MB, 3)

    Write-Host ""
    Write-Host "Backup completed and verified successfully!" -ForegroundColor Green
    Write-Host ("  File      : {0}" -f $fileInfo.FullName)
    Write-Host ("  Size      : {0} MB ({1} bytes)" -f $sizeMb, $fileInfo.Length)
    Write-Host ("  Format    : PostgreSQL custom format (PGDMP, compressed)")
    Write-Host ("  Includes  : All schemas/tables, pgvector extension, HNSW index, embeddings, company & document records")
    Write-Host ("  Note      : Uploaded PDFs remain in ./storage/ (not duplicated into backups/).")
}
finally {
    Pop-Location
}
