# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Answer Booklet Scanner (Windows 64-bit).

Build on Windows:
    pyinstaller --clean --noconfirm AnswerBookletScanner.spec
"""
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("INSTRUCTIONS.md", "."),
    (os.path.join("windows", "setup_drivers.ps1"), "windows"),
]
bridge_exe = os.path.join("windows", "twain_bridge_x86.exe")
if os.path.isfile(bridge_exe):
    datas.append((bridge_exe, "windows"))
binaries = []
hiddenimports = [
    "PIL._tkinter_finder",
    "PIL.ImageTk",
    "twain",
]

for pkg in ("zxingcpp", "img2pdf", "pikepdf", "lxml", "cv2"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# Deduplicate while preserving order
hiddenimports = list(dict.fromkeys(hiddenimports))

a = Analysis(
    ["scanner_app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "matplotlib", "pandas", "scipy"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AnswerBookletScanner",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    name="AnswerBookletScanner",
)
