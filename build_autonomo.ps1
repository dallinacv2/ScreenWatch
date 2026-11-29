# Construye la version AUTONOMA de ScreenWatch (sin Python ni Tesseract en el PC destino).
#
#   powershell -ExecutionPolicy Bypass -File .\build_autonomo.ps1
#
# Genera:
#   dist\ScreenWatch\                 carpeta lista para usar
#   C:\Users\ACV2\ScreenWatch_Autonomo.zip
#
# Requisitos en el PC de compilacion: Python + PyInstaller + Tesseract instalado
# (solo para copiar el motor OCR a la carpeta tesseract\).

param(
    [switch]$SkipBuild,
    [string]$TesseractSrc = "C:\Program Files\Tesseract-OCR"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# ---------------------------------------------------------------------------
# 1) Carpeta tesseract\ con el motor OCR y los idiomas
# ---------------------------------------------------------------------------
$tessDst = Join-Path $root "tesseract"
if (-not (Test-Path (Join-Path $tessDst "tesseract.exe"))) {
    if (-not (Test-Path (Join-Path $TesseractSrc "tesseract.exe"))) {
        throw "No se encuentra Tesseract en '$TesseractSrc'. Instalalo o pasa -TesseractSrc <ruta>."
    }
    Write-Host "Copiando Tesseract desde $TesseractSrc ..."
    if (Test-Path $tessDst) { Remove-Item $tessDst -Recurse -Force }
    New-Item -ItemType Directory -Path (Join-Path $tessDst "tessdata") -Force | Out-Null
    Copy-Item (Join-Path $TesseractSrc "tesseract.exe") $tessDst
    Copy-Item (Join-Path $TesseractSrc "*.dll") $tessDst
    foreach ($lang in @("eng.traineddata", "spa.traineddata")) {
        $from = Join-Path $root "tessdata\$lang"
        if (-not (Test-Path $from)) {
            $from = Join-Path $TesseractSrc "tessdata\$lang"
        }
        if (Test-Path $from) {
            Copy-Item $from (Join-Path $tessDst "tessdata")
        }
    }
}

# ---------------------------------------------------------------------------
# 2) PyInstaller (modo carpeta)
# ---------------------------------------------------------------------------
if (-not $SkipBuild) {
    Write-Host "Compilando con PyInstaller ..."
    python -m PyInstaller --noconfirm --clean ScreenWatch.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller fallo (codigo $LASTEXITCODE)." }
}

$dist = Join-Path $root "dist\ScreenWatch"
if (-not (Test-Path (Join-Path $dist "ScreenWatch.exe"))) {
    throw "No existe dist\ScreenWatch\ScreenWatch.exe. Ejecuta sin -SkipBuild."
}

# ---------------------------------------------------------------------------
# 3) Recursos junto al ejecutable
# ---------------------------------------------------------------------------
Write-Host "Copiando recursos ..."
foreach ($d in @("tesseract", "tessdata", "data", "bin")) {
    $dest = Join-Path $dist $d
    if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
    Copy-Item -Path (Join-Path $root $d) -Destination $dest -Recurse -Force
}
Copy-Item (Join-Path $root "README.md") $dist -Force

# ---------------------------------------------------------------------------
# 4) Lanzadores .bat propios de la version autonoma
# ---------------------------------------------------------------------------
$batEjecutar = @"
@echo off
REM ScreenWatch - Abrir la app (modo Solo pistas, color Rojo).
setlocal
cd /d "%~dp0"
"ScreenWatch.exe" live --only-clues --ask-window --auto-start %*
if errorlevel 1 pause
endlocal
"@

$batVivo = @"
@echo off
REM ScreenWatch - Vigilancia completa (texto general + pistas).
setlocal
cd /d "%~dp0"
"ScreenWatch.exe" live %*
if errorlevel 1 pause
endlocal
"@

$batVideo = @"
@echo off
REM ScreenWatch - Analiza un video.
REM Uso: arrastra un video sobre este archivo, o:
REM      ANALIZAR_VIDEO.bat "C:\ruta\al\video.mp4" [opciones]
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  echo Uso: ANALIZAR_VIDEO.bat "ruta\al\video.mp4" [opciones]
  echo.
  echo Opciones utiles:
  echo   --fps 2            fotogramas por segundo a analizar
  echo   --region x,y,w,h   analizar solo una region
  echo   --no-annotate      no generar el video anotado
  pause
  exit /b 1
)
"ScreenWatch.exe" video %*
if errorlevel 1 pause
endlocal
"@

$batCompartir = @"
@echo off
REM ScreenWatch - Compartir las pistas con un enlace publico.
setlocal
cd /d "%~dp0"
"ScreenWatch.exe" share --public --open %*
if errorlevel 1 pause
endlocal
"@

$batVer = @"
@echo off
REM ScreenWatch - Abrir la carpeta de pistas.
setlocal
cd /d "%~dp0"
if not exist "output" mkdir "output"
start "" "output"
endlocal
"@

# Quitar lanzadores antiguos basados en Python, si quedaron de una copia.
# (Antes de escribir los nuevos: en Windows los nombres no distinguen
# mayusculas/minusculas.)
foreach ($old in @(
    "iniciar_solo_pistas.bat", "iniciar_vivo.bat", "analizar_video.bat",
    "compartir_pistas.bat", "ver_pistas.bat", "INSTALAR.bat", "requirements.txt"
)) {
    $p = Join-Path $dist $old
    if (Test-Path $p) { Remove-Item $p -Force }
}

$enc = New-Object System.Text.ASCIIEncoding
[System.IO.File]::WriteAllText((Join-Path $dist "EJECUTAR.bat"), $batEjecutar, $enc)
[System.IO.File]::WriteAllText((Join-Path $dist "INICIAR_VIVO.bat"), $batVivo, $enc)
[System.IO.File]::WriteAllText((Join-Path $dist "ANALIZAR_VIDEO.bat"), $batVideo, $enc)
[System.IO.File]::WriteAllText((Join-Path $dist "COMPARTIR_PISTAS.bat"), $batCompartir, $enc)
[System.IO.File]::WriteAllText((Join-Path $dist "VER_PISTAS.bat"), $batVer, $enc)

# Los .bat deben usar saltos de linea CRLF (los escribe cmd.exe).
foreach ($name in @("EJECUTAR.bat", "INICIAR_VIVO.bat", "ANALIZAR_VIDEO.bat", "COMPARTIR_PISTAS.bat", "VER_PISTAS.bat")) {
    $p = Join-Path $dist $name
    $t = [System.IO.File]::ReadAllText($p)
    $t = $t -replace "`r?`n", "`r`n"
    [System.IO.File]::WriteAllText($p, $t, $enc)
}

# ---------------------------------------------------------------------------
# 5) LEEME.txt
# ---------------------------------------------------------------------------
$leeme = @"
ScreenWatch - Version AUTONOMA (no necesita instalar nada)
==========================================================

Esta carpeta ya incluye TODO lo necesario: Python, OpenCV, el motor OCR
Tesseract y los modelos de idioma. No hace falta instalar Python ni
Tesseract en el PC.

COMO USARLA
-----------
1. Descomprime la carpeta donde quieras (por ejemplo C:\ScreenWatch).
   Evita ejecutarla desde dentro del ZIP.
2. Abre el video en el navegador.
3. Doble clic en EJECUTAR.bat.
4. En la ventana de ScreenWatch pulsa "Elegir ventana..." y selecciona la
   ventana del navegador (debe medir al menos ~700 px de ancho).
5. Deja "Solo pistas" y "Color: Rojo" y pulsa "Iniciar".

Las pistas se guardan en output\live_<fecha>\pistas.txt y como recortes
JPG en output\live_<fecha>\pistas\.

OTROS ACCESOS
-------------
- INICIAR_VIVO.bat ....... vigilancia completa (texto general + pistas).
- ANALIZAR_VIDEO.bat ..... arrastra un video sobre el para analizarlo.
- COMPARTIR_PISTAS.bat ... crea un enlace publico para ver las pistas.
- VER_PISTAS.bat ......... abre la carpeta output.

NOTAS
-----
- La primera vez, Windows puede pedir permiso o avisar de que el programa
  no tiene firma digital. Es normal: pulsa "Mas informacion" -> "Ejecutar
  de todas formas".
- Si el antivirus bloquea el .exe, anade la carpeta a las exclusiones.
- El enlace publico (Cloudflare) es temporal y cambia al reiniciar.
- Para cerrar la app: pulsa "Detener" y cierra la ventana.

Mas informacion: README.md
"@
[System.IO.File]::WriteAllText((Join-Path $dist "LEEME.txt"), $leeme, (New-Object System.Text.UTF8Encoding($true)))

# ---------------------------------------------------------------------------
# 6) ZIP final
# ---------------------------------------------------------------------------
$zip = "C:\Users\ACV2\ScreenWatch_Autonomo.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Write-Host "Comprimiendo en $zip ..."
# Usamos Python para que las rutas internas del ZIP usen "/" (compatible con
# cualquier descompresor, no solo con el Explorador de Windows).
python -c "import shutil; shutil.make_archive(r'C:\Users\ACV2\ScreenWatch_Autonomo', 'zip', root_dir=r'$(Split-Path $dist)', base_dir='ScreenWatch')"
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host ""
Write-Host "Listo:"
Write-Host "  Carpeta: $dist"
Write-Host "  ZIP    : $zip ($mb MB)"
