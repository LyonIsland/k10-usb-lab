$ErrorActionPreference = 'Stop'
$pidFile = Join-Path $PSScriptRoot '.local\console.pid'
if (Test-Path -LiteralPath $pidFile) {
    $consolePid = [int](Get-Content -LiteralPath $pidFile)
    $processes = Get-CimInstance Win32_Process
    $parent = $processes | Where-Object { $_.ProcessId -eq $consolePid -and $_.CommandLine -match 'console_server.py' }
    if ($parent) {
        $children = $processes | Where-Object { $_.ParentProcessId -eq $consolePid -and $_.CommandLine -match 'console_server.py' }
        foreach ($child in $children) { Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue }
        Stop-Process -Id $consolePid -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $pidFile
}
Write-Output 'Console stopped.'
