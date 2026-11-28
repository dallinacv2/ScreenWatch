@echo off
REM ScreenWatch - modo "Solo pistas".
REM Abre la app, desactiva el texto general y pregunta que ventana seguir.
setlocal
cd /d "%~dp0"
python screenwatch.py live --only-clues --ask-window --auto-start %*
if errorlevel 1 pause
endlocal
