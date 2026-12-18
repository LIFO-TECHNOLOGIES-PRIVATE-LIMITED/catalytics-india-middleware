@echo off
setlocal
rem ============================================================================
rem  KRR AIR GAS Middleware - remove the auto-start Scheduled Task (and any
rem  stale registry Run-key entry from older installs).
rem  RUN AS ADMINISTRATOR.
rem ============================================================================

set "APP_NAME=KRRAirGasMiddlewareDashboard"

net session >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Please run this as Administrator ^(right-click ^> Run as administrator^).
    exit /b 1
)

schtasks /Delete /TN "%APP_NAME%" /F >nul 2>&1
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "%APP_NAME%" /f >nul 2>&1

echo [OK] Auto-start removed for '%APP_NAME%'.
echo      (The middleware will no longer start automatically at login.)
endlocal
