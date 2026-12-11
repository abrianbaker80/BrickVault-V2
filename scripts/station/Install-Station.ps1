#Requires -Version 7.6
[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9-]{0,39}$')][string]$InstanceName = 'intake-station',
    [string]$Python = (Get-Command python.exe -ErrorAction Stop).Source,
    [switch]$Camera,
    [switch]$StartAtLogon
)
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA ('BrickVault-V2\stations\' + $InstanceName)))
$statePath = Join-Path $rootPath 'state'
if ($Camera -and !(Get-Command ffmpeg.exe -ErrorAction SilentlyContinue)) {
    & winget.exe install --id Gyan.FFmpeg --exact --scope user --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE) { throw 'FFmpeg installation failed.' }
    $env:PATH = (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links') + ';' + $env:PATH
    $null = Get-Command ffmpeg.exe -CommandType Application -ErrorAction Stop
}
$versionPath = Join-Path $rootPath 'versions'
$state = New-Item -ItemType Directory -Path $statePath -Force
& (Join-Path $PSScriptRoot '../foundation/Protect-Directory.ps1') -LiteralPath $rootPath
& (Join-Path $PSScriptRoot '../foundation/Protect-Directory.ps1') -LiteralPath $state.FullName
$files = @('connector.py','camera.py','labels.py','scale.py','requirements.txt')
$fingerprints = foreach ($file in $files) { (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file)).Hash }
$hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData(
    [Text.Encoding]::ASCII.GetBytes(($fingerprints -join '')))).ToLowerInvariant()
$releasePath = Join-Path $versionPath $hash
$stamp = Join-Path $releasePath 'installed'
if (!(Test-Path -LiteralPath $stamp)) {
    $null = New-Item -ItemType Directory -Path $releasePath -Force
    foreach ($file in $files) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $releasePath -Force }
    & $Python -m venv (Join-Path $releasePath 'venv')
    if ($LASTEXITCODE) { throw 'Unable to create the user-local station environment.' }
    $interpreter = Join-Path $releasePath 'venv\Scripts\python.exe'
    & $interpreter -m pip --disable-pip-version-check --no-input install -r (Join-Path $releasePath 'requirements.txt')
    if ($LASTEXITCODE) { throw 'Station dependencies failed to install.' }
    & $interpreter -c 'import win32print, win32crypt, serial, PIL.ImageWin, requests'
    if ($LASTEXITCODE) { throw 'Station dependencies failed verification.' }
    [IO.File]::WriteAllText($stamp,$hash)
}
$client = Join-Path $releasePath 'connector.py'
$interpreter = Join-Path $releasePath 'venv\Scripts\python.exe'
Write-Output "Station installed. To list devices: & '$interpreter' '$client' inventory"
Write-Output "Station state: $statePath"
if ($StartAtLogon) {
    if (!(Test-Path -LiteralPath (Join-Path $statePath 'station.json'))) {
        throw 'Pair this station before enabling startup.'
    }
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $taskName = 'BrickVault V2 Intake Station'
    if ($InstanceName -ne 'intake-station') { $taskName += ' (' + $InstanceName + ')' }
    $description = 'Runs the paired BrickVault V2 intake connector in the interactive user session.'
    $existing = Get-ScheduledTask -TaskPath '\' -TaskName $taskName -ErrorAction SilentlyContinue
    if ($existing -and $existing.Description -ne $description) { throw 'Task name is already in use.' }
    $action = New-ScheduledTaskAction -Execute (Join-Path $releasePath 'venv\Scripts\pythonw.exe') -Argument ('"{0}" --state "{1}" run' -f $client,$statePath)
    $settings = New-ScheduledTaskSettingsSet -RestartCount 20 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $owner
    $drain = Join-Path $statePath 'drain'
    if ($existing -and $existing.State -eq 'Running') {
        [IO.File]::WriteAllText($drain, 'Finish the current device job before the scheduled task changes.')
        $deadline = [DateTime]::UtcNow.AddSeconds(90)
        while ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Current device work has not yet drained. Inspect the station log before updating.' }
            Start-Sleep -Seconds 1
        }
    }
    Register-ScheduledTask -TaskName $taskName -Description $description -Action $action -Settings $settings -Principal $principal -Trigger $trigger -Force | Out-Null
    if (Test-Path -LiteralPath $drain) { Remove-Item -LiteralPath $drain }
    Start-ScheduledTask -TaskName $taskName
    Get-ScheduledTask -TaskName $taskName | Select-Object TaskName,State
}
