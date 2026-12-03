param([double]$Hours = 12)
$ErrorActionPreference = 'Stop'
$runtimeDir = Join-Path $PSScriptRoot '.local'
$pidFile = Join-Path $runtimeDir 'ota-watcher.pid'
if (Test-Path -LiteralPath $pidFile) {
    $watcherPid = [int](Get-Content -LiteralPath $pidFile)
    $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $watcherPid"
    if ($existing -and $existing.CommandLine -match 'continue_ota_on_connect.py') {
        Write-Output "OTA continuation already running: PID $watcherPid"
        exit 0
    }
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$script = Join-Path $PSScriptRoot 'continue_ota_on_connect.py'
$arguments = @('-X','utf8',('"' + $script + '"'),'--hours',$Hours)
$process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDir 'ota-auto.stdout.log') -RedirectStandardError (Join-Path $runtimeDir 'ota-auto.stderr.log')
Set-Content -LiteralPath $pidFile -Value $process.Id
Write-Output "One-shot OTA continuation started: PID $($process.Id), expiry $Hours hours."
