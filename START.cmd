@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "P=.venv\Scripts\python.exe"
if not exist "%P%" (
  python -c "import sys,venv;sys.exit(sys.version_info < (3,10))"
  if errorlevel 1 goto fail
  python -m venv .venv
  if errorlevel 1 goto fail
)
echo 请先打开 Joplin 并开启 Web Clipper 服务。选 1 开启写入并保留弹窗确认，选 2 仅允许读取。
echo 1  Install or update - WRITE with local confirmation
echo 2  Install or update - READ ONLY
echo 3  Diagnose
echo 4  Index / scheduled refresh
echo 5  Offline self tests
choice /C 12345 /N /M "Choose 1-5: "
set "n=%errorlevel%"
if "%n%"=="5" goto tests
if "%n%"=="4" goto index
if "%n%"=="3" goto diagnose
if not "%n%"=="1" if not "%n%"=="2" exit /b 1
"%P%" -m pip install --timeout 90 -r requirements.txt
if errorlevel 1 goto fail
if "%n%"=="1" (
  "%P%" manage.py write
) else (
  "%P%" manage.py readonly
)
if errorlevel 1 goto fail
goto done
:tests
"%P%" -c "import mcp,httpx,pypdf,pypdfium2,docx,openpyxl,PIL" 2>nul
if errorlevel 1 (
  echo Install Python dependencies first with option 1 or 2, or follow README.md for offline tests.
  goto fail
)
"%P%" selftest.py
if errorlevel 1 goto fail
goto done
:index
"%P%" manage.py index
if errorlevel 1 goto fail
goto done
:diagnose
"%P%" manage.py diagnose
if errorlevel 1 goto fail
goto done
:fail
echo Setup or test failed. Check README.md.
pause
exit /b 1
:done
pause
