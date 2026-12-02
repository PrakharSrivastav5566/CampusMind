<#
.SYNOPSIS
    Restore a CampusMind PostgreSQL custom-format (.dump) backup inside Docker Compose.

.DESCRIPTION
    Restores all schemas, pgvector extensions, vector embeddings, HNSW indexes, company
    records, and document metadata from a .dump archive created by backup-db.ps1.
    Supports restoring into the primary CampusMind database or a temporary test database
    via -TargetDb.

.EXAMPLE
    .\scripts\restore-db.ps1

.EXAMPLE
    .\scripts\restore-db.ps1 -BackupFile .\backups\campusmind_backup_20261129_232500.dump -Yes

.EXAMPLE
    .\scripts\restore-db.ps1 -BackupFile .\backups\campusmind_backup_20261129_232500.dump -TargetDb campusmind_restore_test -Yes
#>
[CmdletBinding()]
param(
    [string]$BackupFile = "",
    [string]$TargetDb = "",
    [switch]$Yes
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
    $defaultDb = Get-EnvConfigValue -EnvFilePath $envFile -Key "POSTGRES_DB" -DefaultValue "campusmind"
    if ([string]::IsNullOrWhiteSpace($TargetDb)) {
        $TargetDb = $defaultDb
    }

    if ($TargetDb -notmatch "^[A-Za-z_][A-Za-z0-9_]*$") {
        throw "Invalid target database name '$TargetDb'. Only letters, digits, and underscores are allowed."
    }

    $backupsDir = Join-Path $ProjectRoot "backups"
    if ([string]::IsNullOrWhiteSpace($BackupFile)) {
        if (-not (Test-Path $backupsDir)) {
            throw "No backups directory found at '$backupsDir'."
        }
        $latestDump = Get-ChildItem -Path $backupsDir -Filter "*.dump" -File |
            Sort-Object LastWriteTimeUtc -Descending |
            Select-Object -First 1
        if ($null -eq $latestDump) {
            throw "No .dump backup files found in '$backupsDir'."
        }
        $resolvedBackup = $latestDump.FullName
    } else {
        if ([System.IO.Path]::IsPathRooted($BackupFile)) {
            $resolvedBackup = $BackupFile
        } else {
            $resolvedBackup = Join-Path $ProjectRoot $BackupFile
        }
    }

    if (-not (Test-Path $resolvedBackup)) {
        throw "Backup file not found: '$resolvedBackup'"
    }

    # Verify PostgreSQL custom dump magic header ("PGDMP")
    $fs = [System.IO.File]::OpenRead($resolvedBackup)
    try {
        $headerBytes = New-Object byte[] 5
        $bytesRead = $fs.Read($headerBytes, 0, 5)
        $magic = [System.Text.Encoding]::ASCII.GetString($headerBytes, 0, $bytesRead)
        if ($magic -ne "PGDMP") {
            throw "File '$resolvedBackup' is not a valid PostgreSQL custom-format (.dump) archive."
        }
    }
    finally {
        $fs.Dispose()
    }

    $postgresContainerId = (& docker compose ps -q postgres 2>$null | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($postgresContainerId)) {
        Write-Host "Starting postgres service..." -ForegroundColor Cyan
        & docker compose up -d --wait postgres
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to start postgres service."
        }
    }

    # Check if target database already exists and contains tables
    $dbExistsOut = (& docker compose exec -T postgres psql -U $pgUser -d postgres -tAc ("SELECT 1 FROM pg_database WHERE datname = '{0}'" -f $TargetDb) | Out-String).Trim()
    $isMainDb = ($TargetDb -eq $defaultDb)

    if ($dbExistsOut -eq "1" -and (-not $Yes)) {
        $prompt = "Database '$TargetDb' already exists and will be cleanly recreated from '$resolvedBackup'. Continue? [y/N]"
        $answer = Read-Host $prompt
        if ($answer -notmatch "^(y|yes)$") {
            Write-Host "Restore cancelled. Existing database was left untouched." -ForegroundColor Yellow
            exit 0
        }
    }

    $backendContainerId = (& docker compose ps -q backend 2>$null | Out-String).Trim()
    $backendWasRunning = $false
    if ($isMainDb -and (-not [string]::IsNullOrWhiteSpace($backendContainerId))) {
        $backendStatus = (& docker inspect -f "{{.State.Running}}" $backendContainerId 2>$null | Out-String).Trim()
        if ($backendStatus -eq "true") {
            $backendWasRunning = $true
            Write-Host "Temporarily stopping 'backend' container to release database connections..." -ForegroundColor Cyan
            & docker compose stop backend | Out-Null
        }
    }

    $containerTempDump = "/tmp/campusmind_restore_{0}.dump" -f ([guid]::NewGuid().ToString("N"))

    try {
        Write-Host ("Copying backup '{0}' into postgres container..." -f (Split-Path -Leaf $resolvedBackup)) -ForegroundColor Cyan
        & docker compose cp $resolvedBackup ("postgres:{0}" -f $containerTempDump)
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to copy backup into postgres container."
        }

        Write-Host "Recreating target database '$TargetDb' cleanly..." -ForegroundColor Cyan
        & docker compose exec -T postgres psql -U $pgUser -d postgres -v ON_ERROR_STOP=1 -c ("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{0}' AND pid <> pg_backend_pid();" -f $TargetDb) | Out-Null
        & docker compose exec -T postgres psql -U $pgUser -d postgres -v ON_ERROR_STOP=1 -c ('DROP DATABASE IF EXISTS "{0}";' -f $TargetDb)
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to drop existing database '$TargetDb'."
        }

        & docker compose exec -T postgres psql -U $pgUser -d postgres -v ON_ERROR_STOP=1 -c ('CREATE DATABASE "{0}" OWNER "{1}" TEMPLATE template0 ENCODING ''UTF8'';' -f $TargetDb, $pgUser)
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create database '$TargetDb'."
        }

        Write-Host "Running pg_restore into '$TargetDb'..." -ForegroundColor Cyan
        & docker compose exec -T postgres pg_restore `
            -U $pgUser `
            -d $TargetDb `
            --no-owner `
            --no-privileges `
            --exit-on-error `
            $containerTempDump

        if ($LASTEXITCODE -ne 0) {
            throw "pg_restore failed on '$TargetDb' (exit code $LASTEXITCODE)."
        }

        Write-Host ""
        Write-Host "Verifying restored pgvector extension, indexes, and table row counts..." -ForegroundColor Cyan
        & docker compose exec -T postgres psql -U $pgUser -d $TargetDb -c "\dx" -c "SELECT indexname FROM pg_indexes WHERE tablename = 'document_chunks' ORDER BY indexname;" -c "SELECT table_name, (xpath('/row/cnt/text()', xml_count))[1]::text::int AS row_count FROM (SELECT table_name, query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '') AS xml_count FROM information_schema.tables WHERE table_schema = 'public') t ORDER BY table_name;"
        if ($LASTEXITCODE -ne 0) {
            throw "Post-restore verification query failed."
        }

        Write-Host ("Restore into '{0}' completed and verified!" -f $TargetDb) -ForegroundColor Green
    }
    finally {
        & docker compose exec -T postgres rm -f $containerTempDump | Out-Null
        if ($backendWasRunning) {
            Write-Host "Restarting 'backend' container..." -ForegroundColor Cyan
            & docker compose start backend | Out-Null
        }
    }
}
finally {
    Pop-Location
}
