@echo off
title YunSheng
chcp 65001 >nul
cd /d "%~dp0"

rem ============================================================
rem  Keep this file pure ASCII.
rem  cmd counts line offsets with the code page active at launch;
rem  switching to 65001 with non-ASCII content corrupts parsing.
rem ============================================================

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python not found.
  echo         Install Python 3.10+ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

rem ---- interpreter version ----
rem Do NOT write ">=" inside python -c: cmd treats > as redirection even in quotes.
set "PYVER=0"
for /f "delims=" %%v in ('python -c "import sys;print(sys.version_info[0]*100+sys.version_info[1])" 2^>nul') do set "PYVER=%%v"
if %PYVER% LSS 310 (
  echo [ERROR] Python 3.10 or newer required. Current:
  python -V
  pause
  exit /b 1
)

rem ---- check each dependency, install only the missing ones ----
set "MISSING="
python -c "import requests" >nul 2>nul || set "MISSING=%MISSING% requests"
python -c "import mutagen"  >nul 2>nul || set "MISSING=%MISSING% mutagen"
python -c "import qrcode"   >nul 2>nul || set "MISSING=%MISSING% qrcode"
python -c "import PIL"      >nul 2>nul || set "MISSING=%MISSING% pillow"
python -c "import websocket" >nul 2>nul || set "MISSING=%MISSING% websocket-client"
python -c "import pypinyin"  >nul 2>nul || set "MISSING=%MISSING% pypinyin"

if not defined MISSING goto :deps_ok

echo.
echo ======================================================
echo   Missing packages:%MISSING%
echo   Installing now, first run may take a minute...
echo ======================================================
python -m pip install --disable-pip-version-check%MISSING%
if errorlevel 1 (
  echo.
  echo   Default index failed, retrying with Tsinghua mirror...
  python -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple%MISSING%
)
if errorlevel 1 (
  echo.
  echo [ERROR] Install failed. Run this manually:
  echo         python -m pip install%MISSING%
  echo.
  pause
  exit /b 1
)
echo.
echo   Dependencies ready.

:deps_ok
echo.
echo Starting YunSheng... browser opens automatically. Close this window to stop.
echo.
python app.py
if errorlevel 1 (
  echo.
  echo [ERROR] Server exited unexpectedly. See the message above.
  pause
)
