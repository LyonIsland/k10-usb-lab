# Run in an elevated PowerShell only if another LAN device cannot reach the console.
$ErrorActionPreference = 'Stop'
$pythonPath = & (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -c 'import sys; print(sys._base_executable)'
$ruleName = 'K10 Local Console 8766'
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8766 -RemoteAddress LocalSubnet -Profile Any -Program $pythonPath | Out-Null
}
Write-Output 'K10 console TCP 8766 is allowed from the local subnet.'
