@echo off
setlocal
title FireCast - SlopWorks
set "PYTHONUTF8=1"
cd /d "%~dp0FireCast" || goto failed
where python.exe >nul 2>nul
if errorlevel 1 (
  py -3 -B app.py "%~f1"
) else (
  python.exe -B app.py "%~f1"
)
if not errorlevel 1 exit /b 0
:failed
echo.
echo FireCast could not start. See FireCast\README.md for setup.
pause
exit /b 1
