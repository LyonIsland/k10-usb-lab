@echo off
setlocal
set "PYTHONUTF8=1"
"%~dp0.venv\Scripts\python.exe" -X utf8 "%~dp0k10.py" %*
exit /b %errorlevel%
