@echo off
REM Prueba de regresion con el clip de referencia (no usa la app en vivo).
setlocal
cd /d "%~dp0"
python tests\test_clip_regresion.py %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo Prueba superada.) else (echo Prueba fallida.)
pause
endlocal
