<#
.SYNOPSIS
Installs agent-disk-hygiene: shows a preview, asks, then registers a daily task.

.EXAMPLE
.\install.ps1 -Roots 'C:\dev','D:\work'

.PARAMETER Roots
Folders where your agents and projects live. Used only when no config.toml is installed yet.

.PARAMETER At
Time of the daily run, for example 04:00. A missed run starts when the PC is on again.

.PARAMETER Yes
Register the daily task without asking.
#>
param(
    [string[]]$Roots = @(),
    [string]$At = '04:00',
    [string]$InstallDir = (Join-Path $HOME '.agent-disk-hygiene'),
    [string]$TaskName = 'AgentDiskHygiene',
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'

# Find Python 3.11 or newer. The question goes to each candidate, because Windows has a
# fake python.exe that only opens the Store. _base_executable skips virtual environments.
$ask = 'import sys; print(sys._base_executable if sys.version_info >= (3, 11) else str())'
$python = $null
foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {
    if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
    $options = @($candidate | Select-Object -Skip 1) + @('-I', '-c', $ask)
    try { $found = & $candidate[0] $options 2>$null | Select-Object -First 1 } catch { $found = $null }
    if ($found -and (Test-Path -LiteralPath $found)) { $python = $found; break }
}
if (-not $python) { throw 'Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/ and run this again.' }
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $python }

$InstallDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir)
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$script = Join-Path $InstallDir 'hygiene.py'
$config = Join-Path $InstallDir 'config.toml'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'hygiene.py') -Destination $script -Force

if (Test-Path -LiteralPath $config) {
    Write-Host "Keeping your settings: $config"
    if ($Roots) { Write-Warning "-Roots is ignored, because settings exist. Edit 'roots' in $config instead." }
} else {
    $text = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'config.toml'))
    if ($Roots) {
        if ($Roots -match "'") { throw "A folder name with a ' in it must be added to $config by hand." }
        $list = ($Roots | ForEach-Object { "'$_'" }) -join ', '
        $text = $text.Replace("`nroots = []", "`nroots = [$list]")
    }
    [IO.File]::WriteAllText($config, $text)  # UTF-8 without byte order mark
}

Write-Host "`nPreview. Nothing is deleted now. A full drive can take several minutes.`n"
& $python -I $script
if ($LASTEXITCODE -ne 0) { throw "The preview failed. Nothing was scheduled. See $InstallDir\logs" }

Write-Host "`nThe daily run deletes such items for good. They do not go to the Recycle Bin."
if (-not $Yes -and (Read-Host "Switch on the daily cleanup at $At? Type YES") -ne 'YES') {
    Write-Host "Not switched on. Change $config if you like, then run install.ps1 again."
    return
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-I `"$script`" --delete" -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 12)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description 'Deletes idle build folders, old Temp entries and crash dumps that AI coding agents leave behind.' | Out-Null
Write-Host "Done. Task '$TaskName' runs every day at $At."
Write-Host "Settings: $config"
Write-Host "Logs:     $InstallDir\logs"
