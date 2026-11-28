@echo off
REM Abre la carpeta donde se guardan las pistas captadas (una subcarpeta por sesion).
setlocal
cd /d "%~dp0"
if not exist "output" mkdir "output"
start "" explorer "%~dp0output"
endlocal
