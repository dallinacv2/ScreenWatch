@echo off
REM ScreenWatch - crea un enlace publico para ver las pistas desde el movil
REM u otro sitio. La primera vez descarga el tunel de Cloudflare.
setlocal
cd /d "%~dp0"
echo Creando enlace publico para las pistas...
echo.
python screenwatch.py share --public --open
if errorlevel 1 pause
endlocal
