@echo off
rem Windows launcher for scripts\dev.ps1, so "scripts\dev up" works from cmd or PowerShell.
rem Windows opens .ps1 files in Notepad when they are not run from a PowerShell window.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0dev.ps1" %*
exit /b %ERRORLEVEL%
