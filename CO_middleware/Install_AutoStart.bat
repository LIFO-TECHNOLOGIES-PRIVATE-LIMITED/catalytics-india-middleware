@echo off
setlocal

rem ============================================================================
rem  Auto-start installer for the CO Middleware dashboard.
rem
rem  The EXE is built with --uac-admin (it needs elevation). An HKCU "Run" entry
rem  CANNOT launch an elevated EXE silently at login (it triggers a UAC prompt and
rem  fails to auto-start). So we register a Task Scheduler task that runs AT LOGON
rem  with HIGHEST privileges, which elevates without a prompt.
rem
rem  /F overwrites any existing task, so re-running this after moving the folder
rem  refreshes the (quoted) exe path and fixes a 0x80070002 "file not found" task.
rem
rem  Run this ONCE, as Administrator, from the folder containing the EXE.
rem ============================================================================

set "APP_NAME=ChennaiOxygenMiddlewareDashboard"
set "EXE_PATH=%~dp0co_middleware_dashboard.exe"
set "ENV_PATH=%~dp0.env"

if not exist "%EXE_PATH%" (
    echo [ERROR] co_middleware_dashboard.exe not found in this folder.
    echo Place this script next to co_middleware_dashboard.exe and run again.
    pause
    exit /b 1
)

rem Persist the env path so the elevated task's EXE finds its config.
reg add "HKCU\Environment" /v "TALLY_ENV_PATH" /t REG_SZ /d "%ENV_PATH%" /f >nul

rem Create/refresh the elevated at-logon task pointing at THIS exe (quoted path).
schtasks /Create /TN "%APP_NAME%" /TR "\"%EXE_PATH%\"" /SC ONLOGON /RL HIGHEST /F
if errorlevel 1 (
    echo [ERROR] Failed to create the scheduled task. Run this file as Administrator.
    pause
    exit /b 1
)

rem Remove any stale HKCU Run entries so the EXE is not launched a second,
rem non-elevated time on login (double start / port 8787 clash).
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "%APP_NAME%" /f >nul 2>&1
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "COMiddlewareDashboard" /f >nul 2>&1

echo.
echo [OK] Auto-start installed as an ELEVATED scheduled task: %APP_NAME%
echo      The dashboard will start automatically (elevated) on next Windows login.
echo      TALLY_ENV_PATH: %ENV_PATH%
echo.
pause
endlocal
