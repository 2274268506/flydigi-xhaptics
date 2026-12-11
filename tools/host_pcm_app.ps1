# SPDX-License-Identifier: GPL-3.0-or-later
# No driver/service/stream actions. Plan is read-only; Apply/Rollback are explicit.
[CmdletBinding()]
param(
    [ValidateSet('Plan','Apply','Rollback')][string]$Action = 'Plan',
    [string]$AppsPath = 'C:\Program Files\Apollo\config\apps.json',
    [string]$ExpectedSha256 = '',
    [string]$AuditPath = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$name = 'XHaptics PCM Observer'

function Get-Revision([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Assert-Regular([string]$Path) {
    $item = Get-Item -LiteralPath $Path
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected a regular file, not a directory or reparse point'
    }
}
Assert-Regular $AppsPath
$AppsPath = (Resolve-Path -LiteralPath $AppsPath).Path
$revision = Get-Revision $AppsPath
$config = [IO.File]::ReadAllText($AppsPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
if ($null -eq $config.apps -or $config.apps -isnot [Array]) { throw 'Expected apps array' }
$observerEntries = @($config.apps | Where-Object { $_.name -eq $name })
if ($Action -eq 'Plan') {
    [PSCustomObject]@{
        action = 'read-only-plan'; apps_sha256 = $revision; existing_apps = $config.apps.Count
        proposed_name = $name; existing_observer_entries = $observerEntries.Count
        can_append = ($observerEntries.Count -eq 0)
        proposed = @{
            name = $name; 'dualsense-haptics' = $true
            'allow-client-commands' = $false; 'exclude-global-prep-cmd' = $true
            'image-path' = 'desktop.png'; uuid = 'fresh UUID generated only on Apply'
        }
        changed_existing_entries = $false; global_gamepad_changed = $false
        starts_stream = $false; restarts_service = $false; installs_driver = $false
    } | ConvertTo-Json -Depth 5 -Compress
    exit 0
}
if ($ExpectedSha256 -notmatch '^[a-fA-F0-9]{64}$' -or $revision -ne $ExpectedSha256.ToLowerInvariant()) {
    throw 'Apps revision changed or explicit ExpectedSha256 missing; re-run Plan'
}
$directory = Split-Path -Parent $AppsPath
$temporary = Join-Path $directory ('.xhaptics-' + [Guid]::NewGuid().ToString('N') + '.tmp')
$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ') + '-' + [Guid]::NewGuid().ToString('N')
$utf8 = New-Object Text.UTF8Encoding($false)
try {
    if ($Action -eq 'Apply') {
        if ($observerEntries.Count -ne 0) { throw 'Observer entry already exists; refusing duplicate or overwrite' }
        $originalEntries = @($config.apps | ForEach-Object { $_ | ConvertTo-Json -Depth 64 -Compress })
        $entry = [PSCustomObject]@{
            name = $name; uuid = [Guid]::NewGuid().ToString()
            'dualsense-haptics' = $true; 'allow-client-commands' = $false
            'exclude-global-prep-cmd' = $true; 'image-path' = 'desktop.png'
        }
        $config.apps = @($config.apps) + @($entry)
        [IO.File]::WriteAllText($temporary, ($config | ConvertTo-Json -Depth 64), $utf8)
        $verified = [IO.File]::ReadAllText($temporary, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if (@($verified.apps | Where-Object { $_.uuid -eq $entry.uuid }).Count -ne 1) { throw 'Staged JSON verification failed' }
        if ($verified.apps.Count -ne $originalEntries.Count + 1) { throw 'Unexpected app count in staged JSON' }
        for ($index = 0; $index -lt $originalEntries.Count; $index++) {
            if (($verified.apps[$index] | ConvertTo-Json -Depth 64 -Compress) -cne $originalEntries[$index]) {
                throw 'Original app entry changed during serialization; refusing replace'
            }
        }
        $backup = Join-Path $directory ('apps.xhaptics-before-' + $stamp + '.json')
        $audit = Join-Path $directory ('apps.xhaptics-audit-' + $stamp + '.json')
        $record = [ordered]@{
            schema = 1; status = 'prepared'; apps_path = $AppsPath; backup_path = $backup
            before_sha256 = $revision; after_sha256 = (Get-Revision $temporary)
            observer_name = $name; observer_uuid = $entry.uuid
            original_entries_changed = $false; host_service_restarted = $false
        }
        [IO.File]::WriteAllText($audit, ($record | ConvertTo-Json -Depth 8), $utf8)
        if ((Get-Revision $AppsPath) -ne $revision) { throw 'Apps file changed before replace; no update performed' }
        [IO.File]::Replace($temporary, $AppsPath, $backup)
        $record.status = 'applied'
        [IO.File]::WriteAllText($audit, ($record | ConvertTo-Json -Depth 8), $utf8)
        [PSCustomObject]@{ action = 'applied'; audit_path = $audit; backup_path = $backup
            apps_sha256 = (Get-Revision $AppsPath); observer_uuid = $entry.uuid
            note = 'Entry appended only; no stream/service/driver action' } | ConvertTo-Json -Compress
    } else {
        if (-not $AuditPath) { throw 'Rollback requires the exact AuditPath from Apply' }
        Assert-Regular $AuditPath
        $audit = Get-Content -Raw -LiteralPath $AuditPath | ConvertFrom-Json
        if ($audit.schema -ne 1 -or $audit.status -ne 'applied' -or
            $audit.apps_path -ne $AppsPath -or $audit.after_sha256 -ne $revision) {
            throw 'Rollback audit does not match the current unmodified apps file'
        }
        $backup = [IO.Path]::GetFullPath($audit.backup_path)
        if ((Split-Path -Parent $backup) -ne $directory) { throw 'Backup must be in the same config directory' }
        Assert-Regular $backup
        if ((Get-Revision $backup) -ne $audit.before_sha256) { throw 'Backup revision mismatch' }
        [IO.File]::WriteAllBytes($temporary, [IO.File]::ReadAllBytes($backup))
        if ((Get-Revision $AppsPath) -ne $revision) { throw 'Apps file changed before rollback' }
        $rollbackBackup = Join-Path $directory ('apps.xhaptics-after-' + $stamp + '.json')
        [IO.File]::Replace($temporary, $AppsPath, $rollbackBackup)
        $audit.status = 'rolled-back'
        [IO.File]::WriteAllText($AuditPath, ($audit | ConvertTo-Json -Depth 8), $utf8)
        [PSCustomObject]@{ action = 'rolled-back'; apps_sha256 = (Get-Revision $AppsPath)
            retained_after_backup = $rollbackBackup } | ConvertTo-Json -Compress
    }
} finally {
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
}
