@echo off
cd /d "%~dp0"

if not exist "%~dp0krr_air_gas_dashboard.exe" (
    echo [ERROR] krr_air_gas_dashboard.exe not found in this folder.
    echo Place this script next to krr_air_gas_dashboard.exe and run again.
    exit /b 1
)

set "TALLY_ENV_PATH=%~dp0.env"
start "" "%~dp0krr_air_gas_dashboard.exe"
