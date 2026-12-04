@echo off
rem Double-click to start QuantScreener (add  -Tunnel  for a public URL).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-windows.ps1" %*
pause
