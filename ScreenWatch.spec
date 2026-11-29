# -*- mode: python ; coding: utf-8 -*-
"""Empaquetado autónomo de ScreenWatch (PyInstaller, modo carpeta).

Genera dist/ScreenWatch/ScreenWatch.exe con Python, OpenCV, numpy, Pillow,
mss y Tkinter dentro. Después el script build_autonomo.ps1 copia junto al
.exe la carpeta tesseract/ (OCR), tessdata/, data/, bin/ y los .bat.
"""

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules("mss")

a = Analysis(
    ["screenwatch.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "setuptools",
        "pip",
        "wheel",
        "matplotlib",
        "scipy",
        "pandas",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ScreenWatch",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ScreenWatch",
)
