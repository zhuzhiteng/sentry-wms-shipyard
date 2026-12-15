# B71: run the admin Playwright suite against the running dev stack.
#
#   1. pg_dump the dev database `sentry` to .run/e2e-ui-backup-<timestamp>.dump
#   2. run admin/e2e/ in the official Playwright image (host network, admin bind mount)
#   3. ALWAYS restore the backup afterwards (pg_restore --clean --if-exists)
#   4. exit code = Playwright exit code; any restore problem forces a non-zero exit
#
# The dump and restore go through `docker exec`/`docker cp` on sentry-db on
# purpose: piping a backup through PowerShell stdin is unreliable here.

param(
  # auto: use the Playwright image when present, otherwise run on the host.
  # container: require the image; host: run admin/e2e with the local Node/npm.
  [ValidateSet('auto', 'container', 'host')]
  [string]$Mode = 'auto'
)

$ErrorActionPreference = 'Stop'

$DbContainer = 'sentry-db'
$DbName = 'sentry'
$PlaywrightImage = 'mcr.microsoft.com/playwright:v1.66.0-noble'
$NodeModulesVolume = 'sentry-e2e-node-modules'

$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$adminDir = Join-Path $repoRoot 'admin'
$runDir = Join-Path $repoRoot '.run'
New-Item -ItemType Directory -Force -Path $runDir | Out-Null

function Invoke-DbScalar {
  param([Parameter(Mandatory = $true)][string]$Sql)
  $output = & docker exec $DbContainer psql -U sentry -d $DbName -Atc $Sql
  if ($LASTEXITCODE -ne 0) {
    throw "psql failed with exit code $LASTEXITCODE"
  }
  return (($output -join "`n").Trim())
}

function Get-KeyCounts {
  $sql = @"
SELECT 'outbound_orders=' || count(*) FROM shipyard_outbound_orders
UNION ALL SELECT 'LOADED_orders=' || count(*) FROM shipyard_outbound_orders WHERE status = 'LOADED'
UNION ALL SELECT 'outbound_tasks=' || count(*) FROM shipyard_outbound_tasks
UNION ALL SELECT 'tickets=' || count(*) FROM shipyard_cargo_tickets
UNION ALL SELECT 'IN_STOCK_tickets=' || count(*) FROM shipyard_cargo_tickets WHERE status = 'IN_STOCK'
UNION ALL SELECT 'ticket_splits=' || count(*) FROM shipyard_ticket_splits
UNION ALL SELECT 'outbound_returns=' || count(*) FROM shipyard_outbound_returns
UNION ALL SELECT 'outbound_reversals=' || count(*) FROM shipyard_outbound_reversals
ORDER BY 1;
"@
  $output = & docker exec $DbContainer psql -U sentry -d $DbName -Atc $sql
  if ($LASTEXITCODE -ne 0) {
    throw "row-count query failed with exit code $LASTEXITCODE"
  }
  return @($output)
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupPath = Join-Path $runDir "e2e-ui-backup-$stamp.dump"
$backupCreated = $false
$beforeCounts = $null
$testExit = 1
$restoreExit = 0

try {
  Write-Host "=== [1/3] backup dev database '$DbName' ==="
  $actualDb = Invoke-DbScalar 'SELECT current_database()'
  if ($actualDb -ne $DbName) {
    throw "Refusing to back up: target database is '$actualDb', expected '$DbName'."
  }

  $tempDump = '/tmp/e2e-ui-backup.dump'
  & docker exec $DbContainer pg_dump -U sentry -d $DbName -Fc -f $tempDump
  if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
  }
  & docker cp "${DbContainer}:${tempDump}" $backupPath
  if ($LASTEXITCODE -ne 0) {
    throw "docker cp (backup) failed with exit code $LASTEXITCODE"
  }
  & docker exec $DbContainer rm -f $tempDump | Out-Null
  if (-not (Test-Path -LiteralPath $backupPath) -or (Get-Item -LiteralPath $backupPath).Length -le 0) {
    throw "Backup file is missing or empty: $backupPath"
  }
  $backupCreated = $true
  Write-Host "backup: $backupPath ($((Get-Item -LiteralPath $backupPath).Length) bytes)"

  $beforeCounts = Get-KeyCounts
  Write-Host 'rows before (also the restore target):'
  $beforeCounts | ForEach-Object { Write-Host "  $_" }

  Write-Host '=== [2/3] run Playwright (admin/e2e) ==='
  $useContainer = $true
  if ($Mode -eq 'host') {
    $useContainer = $false
  } elseif ($Mode -eq 'auto') {
    & docker image inspect $PlaywrightImage *> $null
    $useContainer = ($LASTEXITCODE -eq 0)
  }
  if ($useContainer) {
    & docker image inspect $PlaywrightImage *> $null
    if ($LASTEXITCODE -ne 0) {
      throw "Playwright image '$PlaywrightImage' is not available locally; run with -Mode host or pull it first."
    }
    $containerScript = 'if [ ! -f node_modules/@playwright/test/package.json ]; then npm ci --no-audit --no-fund; fi; ./node_modules/.bin/playwright test'
    & docker run --rm --network host --ipc=host `
      -v "${adminDir}:/app" `
      -v "${NodeModulesVolume}:/app/node_modules" `
      -v "${runDir}:/app/.run" `
      -w /app `
      $PlaywrightImage bash -lc $containerScript
    $testExit = $LASTEXITCODE
  } else {
    Write-Host "Playwright image '$PlaywrightImage' not available; running admin/e2e on the host (deviation from the container requirement)."
    Push-Location $adminDir
    try {
      & npm.cmd run e2e
      $testExit = $LASTEXITCODE
    } finally {
      Pop-Location
    }
  }
  Write-Host "Playwright exit code: $testExit"
} catch {
  Write-Host "ERROR before/while running tests: $_"
  if ($testExit -eq 0) { $testExit = 1 }
} finally {
  if ($backupCreated) {
    try {
      Write-Host '=== [3/3] restore dev database ==='
      $actualDb = Invoke-DbScalar 'SELECT current_database()'
      if ($actualDb -ne 'sentry') {
        throw "Refusing to restore: target database is '$actualDb', expected 'sentry'."
      }
      $afterTestsCounts = Get-KeyCounts
      Write-Host 'rows after tests (before restore):'
      $afterTestsCounts | ForEach-Object { Write-Host "  $_" }

      $tempRestore = '/tmp/e2e-ui-restore.dump'
      & docker cp $backupPath "${DbContainer}:${tempRestore}"
      if ($LASTEXITCODE -ne 0) {
        throw "docker cp (restore) failed with exit code $LASTEXITCODE"
      }
      & docker exec $DbContainer pg_restore --clean --if-exists -U sentry -d $DbName $tempRestore
      if ($LASTEXITCODE -ne 0) {
        throw "pg_restore failed with exit code $LASTEXITCODE"
      }
      & docker exec $DbContainer rm -f $tempRestore | Out-Null

      $afterCounts = Get-KeyCounts
      Write-Host 'rows after restore:'
      $afterCounts | ForEach-Object { Write-Host "  $_" }
      if (($beforeCounts -join "`n") -ne ($afterCounts -join "`n")) {
        throw 'Row counts after restore differ from the pre-run counts.'
      }
      Write-Host "restore verified: key row counts match the pre-run backup ($backupPath)."
    } catch {
      Write-Host "RESTORE FAILED: $_"
      $restoreExit = 1
    }
  } else {
    Write-Host 'No backup was created; nothing to restore.'
  }
}

Write-Host "=== summary: Playwright exit=$testExit, restore exit=$restoreExit ==="
if ($restoreExit -ne 0) { exit 1 }
exit $testExit
