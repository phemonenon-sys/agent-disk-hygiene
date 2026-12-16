<#
.SYNOPSIS
Removes the daily task and the installed files of agent-disk-hygiene.

.PARAMETER KeepSettings
Keep config.toml and the logs.
#>
param(
    [string]$InstallDir = (Join-Path $HOME '.agent-disk-hygiene'),
    [string]$TaskName = 'AgentDiskHygiene',
    [switch]$KeepSettings
)
$ErrorActionPreference = 'Stop'

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed the task '$TaskName'."
} else {
    Write-Host "No task '$TaskName' found."
}

# Delete only the files this tool made. Anything else in the folder stays.
$names = @('hygiene.py', 'preview-done.txt')
if (-not $KeepSettings) { $names += 'config.toml' }
foreach ($name in $names) {
    Remove-Item -LiteralPath (Join-Path $InstallDir $name) -Force -ErrorAction SilentlyContinue
}
$logs = Join-Path $InstallDir 'logs'
if (-not $KeepSettings -and (Test-Path -LiteralPath $logs)) {
    Get-ChildItem -LiteralPath $logs -File | Where-Object Name -Match '^\d{4}-\d\d-\d\d\.log$' | Remove-Item -Force
}
foreach ($folder in @($logs, $InstallDir)) {
    if ((Test-Path -LiteralPath $folder) -and -not (Get-ChildItem -LiteralPath $folder -Force)) {
        Remove-Item -LiteralPath $folder
    }
}
Get-ChildItem -Path (Join-Path ([Environment]::GetFolderPath('Desktop')) 'DISK_SPACE_LOW_?.txt') -ErrorAction SilentlyContinue | Remove-Item -Force

if (Test-Path -LiteralPath $InstallDir) { Write-Host "Kept: $InstallDir" } else { Write-Host "Removed: $InstallDir" }
