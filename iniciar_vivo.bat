@echo off
REM Abre la ventana de vigilancia de ScreenWatch (captura en tiempo real).
setlocal
cd /d "%~dp0"
python screenwatch.py live %*
if errorlevel 1 pause
endlocal
