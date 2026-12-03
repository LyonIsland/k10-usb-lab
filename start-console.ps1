param([string]$Port = 'COM6', [int]$HttpPort = 8766, [switch]$Paused)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$runtimeDir = Join-Path $projectRoot '.local'
New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
$pidFile = Join-Path $runtimeDir 'console.pid'
if (Test-Path -LiteralPath $pidFile) {
    $consolePid = [int](Get-Content -LiteralPath $pidFile)
    $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $consolePid"
    if ($existing -and $existing.CommandLine -match 'console_server.py') {
        Write-Output "Console already running: http://127.0.0.1:$HttpPort"
        exit 0
    }
}
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$script = Join-Path $projectRoot 'console_server.py'
$arguments = @('-X', 'utf8', ('"' + $script + '"'), '--port', $Port, '--http-port', $HttpPort)
if ($Paused) { $arguments += '--paused' }
$process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDir 'console.stdout.log') -RedirectStandardError (Join-Path $runtimeDir 'console.stderr.log')
Set-Content -LiteralPath $pidFile -Value $process.Id
Write-Output "Console PID $($process.Id): http://127.0.0.1:$HttpPort"
