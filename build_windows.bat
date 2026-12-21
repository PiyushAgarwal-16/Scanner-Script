@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ==========================================================
echo  Building Answer Booklet Scanner for Windows (64-bit)
echo ==========================================================

where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python not found in PATH. Install 64-bit Python 3.12+ from https://www.python.org/downloads/
    exit /b 1
)

python -c "import sys, struct; print('Python:', sys.version); assert struct.calcsize('P')*8 == 64, '64-bit Python required'"
if errorlevel 1 (
    echo ERROR: Please use 64-bit Python 3.12+ so the installer matches PaperStream IP ^(TWAIN x64^).
    exit /b 1
)

if not exist ".venv-win\Scripts\python.exe" (
    echo Creating .venv-win...
    python -m venv .venv-win
    if errorlevel 1 exit /b 1
)

set "PY=.venv-win\Scripts\python.exe"
"%PY%" -m pip install --upgrade pip
if errorlevel 1 exit /b 1

"%PY%" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 exit /b 1

echo Verifying imports...
"%PY%" -c "import cv2, zxingcpp, img2pdf, pikepdf, lxml, PIL, numpy, twain, tkinter; print('ALL IMPORTS OK')"
if errorlevel 1 exit /b 1

echo Running PyInstaller...
"%PY%" -m PyInstaller --clean --noconfirm AnswerBookletScanner.spec
if errorlevel 1 exit /b 1

echo.
echo Portable EXE created at:
echo   %CD%\dist\AnswerBookletScanner\AnswerBookletScanner.exe

set "ISCC="
where ISCC.exe >nul 2>nul && set "ISCC=ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"

if defined ISCC (
    echo.
    echo Running Inno Setup to build Windows installer...
    "%ISCC%" "windows\installer.iss"
    if errorlevel 1 exit /b 1
    echo Installer created at:
    echo   %CD%\windows\output\AnswerBookletScanner-Setup.exe
) else (
    echo.
    echo NOTE: Inno Setup 6 not found. Portable build succeeded.
    echo To build the Setup installer too, install Inno Setup 6 from https://jrsoftware.org/isinfo.php
    echo and re-run this script ^(or run: ISCC.exe windows\installer.iss^).
)

echo.
echo Build finished successfully!
