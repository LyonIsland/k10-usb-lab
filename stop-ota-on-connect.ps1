$ErrorActionPreference = 'Stop'
$runtimeDir = Join-Path $PSScriptRoot '.local'
$statePath = Join-Path $runtimeDir 'ota-pending.json'
if (Test-Path -LiteralPath $statePath) {
    $state = Get-Content -Raw -Encoding UTF8 -LiteralPath $statePath | ConvertFrom-Json
    if ($state.state -in @('bootstrapping','wifi_validation')) {
        throw 'An update is active. Wait for completion before stopping the watcher.'
    }
}
$pidFile = Join-Path $runtimeDir 'ota-watcher.pid'
if (Test-Path -LiteralPath $pidFile) {
    $watcherPid = [int](Get-Content -LiteralPath $pidFile)
    $processes = Get-CimInstance Win32_Process
    $parent = $processes | Where-Object { $_.ProcessId -eq $watcherPid -and $_.CommandLine -match 'continue_ota_on_connect.py' }
    if ($parent) {
        foreach ($child in ($processes | Where-Object { $_.ParentProcessId -eq $watcherPid -and $_.CommandLine -match 'continue_ota_on_connect.py' })) {
            Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue
        }
        Stop-Process -Id $watcherPid -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $pidFile
}
$stateJson = @{state='cancelled';message='Automatic continuation stopped.'} | ConvertTo-Json
[System.IO.File]::WriteAllText($statePath,$stateJson,[System.Text.UTF8Encoding]::new($false))
Write-Output 'OTA continuation stopped.'
