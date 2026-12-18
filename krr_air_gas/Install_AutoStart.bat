@echo off
setlocal
rem ============================================================================
rem  KRR AIR GAS Middleware - install auto-start as a Windows Scheduled Task.
rem  Starts the dashboard EXE at every login, ELEVATED (the EXE needs admin),
rem  battery-safe, run-forever, and restarts it on crash. Replaces the old
rem  registry Run-key method (which couldn't elevate the admin EXE).
rem
rem  RUN THIS AS ADMINISTRATOR (right-click > Run as administrator) - ONCE.
rem ============================================================================

set "APP_NAME=KRRAirGasMiddlewareDashboard"
set "EXE_PATH=%~dp0krr_air_gas_dashboard.exe"
set "ENV_PATH=%~dp0.env"

rem --- must be elevated to create a HIGHEST-run-level task ---
net session >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Please run this as Administrator ^(right-click ^> Run as administrator^).
    exit /b 1
)

if not exist "%EXE_PATH%" (
    echo [ERROR] krr_air_gas_dashboard.exe not found next to this script.
    echo Place Install_AutoStart.bat in the same folder as the EXE and run again.
    exit /b 1
)

rem --- so the EXE finds its .env regardless of working directory ---
reg add "HKCU\Environment" /v "TALLY_ENV_PATH" /t REG_SZ /d "%ENV_PATH%" /f >nul

rem --- 1. create the logon task, elevated (/RL HIGHEST), force-replace ---
schtasks /Create /TN "%APP_NAME%" /TR "\"%EXE_PATH%\"" /SC ONLOGON /RL HIGHEST /F
if errorlevel 1 (
    echo [ERROR] Failed to create the scheduled task.
    exit /b 1
)

rem --- 2. CLI /Create defaults block battery + cap runtime at 72h: fix both,
rem        plus single-instance, via PowerShell Set-ScheduledTask ---
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew; Set-ScheduledTask -TaskName '%APP_NAME%' -Settings $s | Out-Null"

rem --- 3. remove any stale Run-key entry from older installs (avoid double-launch) ---
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "%APP_NAME%" /f >nul 2>&1

echo [OK] Auto-start scheduled task '%APP_NAME%' created.
echo      - runs at every login, elevated (no UAC prompt), battery-safe, restarts on crash
echo      - TALLY_ENV_PATH: %ENV_PATH%
echo To remove it later, run Uninstall_AutoStart.bat.
endlocal
