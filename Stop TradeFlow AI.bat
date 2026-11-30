@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-tradeflow.ps1"
echo TradeFlow AI background services stopped.
timeout /t 2 /nobreak >nul
