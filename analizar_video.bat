@echo off
REM Analiza un vídeo con ScreenWatch.
REM Uso:  analizar_video.bat "C:\ruta\al\video.mp4"
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  echo Uso: analizar_video.bat "ruta\al\video.mp4" [opciones]
  echo.
  echo Opciones utiles:
  echo   --fps 2            fotogramas por segundo a analizar
  echo   --generic-fps 1    FPS del OCR de texto general
  echo   --region x,y,w,h   analizar solo una region
  echo   --no-annotate      no generar el video anotado
  pause
  exit /b 1
)
python screenwatch.py video %*
if errorlevel 1 pause
endlocal
