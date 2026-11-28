@echo off
rem ============================================================
rem  One-click startup (double-click to run)
rem
rem  This wrapper only does three things; the real logic lives in scripts\*.ps1:
rem      1) scripts\dev-up.ps1  Docker engine + service containers
rem      2) scripts\start.ps1   backend (8000) + frontend (5173)
rem      3) open the browser
rem  Startup logic is intentionally not duplicated here.
rem ============================================================

rem Keep console output UTF-8 for the PowerShell scripts. This batch file
rem itself stays ASCII-only so cmd.exe cannot misparse Chinese source bytes.
chcp 65001 > nul
setlocal
set "REPO=%~dp0"
title Enterprise Procurement Approval System - One-click Start

rem Prefer PowerShell 7, then fall back to Windows PowerShell 5.1.
set "PSEXE=pwsh.exe"
where pwsh.exe >nul 2>nul
if errorlevel 1 (
    set "PSEXE=powershell.exe"
    echo [!] PowerShell 7 not found; using Windows PowerShell 5.1.
    echo     Startup still works, but PowerShell 7 is recommended.
    echo.
)

echo ============================================================
echo   Enterprise Procurement Approval System - One-click Start
echo ============================================================
echo.

echo [1/3] Starting Docker and database (first run may take 1-2 minutes)...
"%PSEXE%" -NoProfile -ExecutionPolicy Bypass -File "%REPO%scripts\dev-up.ps1"
if errorlevel 1 goto failed

echo.
echo [2/3] Starting backend and frontend in new windows. Keep them open...
"%PSEXE%" -NoProfile -ExecutionPolicy Bypass -File "%REPO%scripts\start.ps1"
if errorlevel 1 goto failed

echo.
echo [3/3] Opening the browser...
start "" "http://localhost:5173/"

echo.
echo ------------------------------------------------------------
echo  Startup complete.
echo    App      http://localhost:5173/       (login at /login)
echo    API docs http://127.0.0.1:8000/docs
echo    Demo     admin / Dev-Passw0rd!
echo.
echo  You may close this window. Closing the backend/frontend windows stops them.
echo  No demo data yet? See RUNBOOK.md for the seed command.
echo ------------------------------------------------------------
echo.
pause
exit /b 0

:failed
echo.
echo ============================================================
echo  Startup failed. See the error above and RUNBOOK.md section 3.
echo ============================================================
echo.
pause
exit /b 1
