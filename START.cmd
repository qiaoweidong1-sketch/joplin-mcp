@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "P=.venv\Scripts\python.exe"
if exist "%P%" goto ready
python -c "import sys,venv;sys.exit(sys.version_info < (3,10))" 2>nul
if errorlevel 1 goto launcher
python -m venv .venv
if errorlevel 1 goto fail
goto ready
:launcher
py -3 -c "import sys,venv;sys.exit(sys.version_info < (3,10))" 2>nul
if errorlevel 1 (
  echo Please install Python 3.10 or newer with pip and Tk from https://www.python.org/downloads/windows/
  goto fail
)
py -3 -m venv .venv
if errorlevel 1 goto fail
:ready
if /I "%~1"=="--manager" goto manager
if /I "%~1"=="--install" (
  set "n=upgrade"
  goto setup
)
if exist ".venv\Lib\site-packages\httpx" "%P%" updates.py
echo 请先打开 Joplin 并开启 Web Clipper 服务。选 1 开启写入并保留弹窗确认，选 2 仅允许读取。
echo 1  Install or update - WRITE with local confirmation
echo 2  Install or update - READ ONLY
echo 3  Diagnose
echo 4  Index / scheduled refresh
echo 5  Offline self tests
echo 6  Check GitHub for updates
echo 7  Roll back Codex to a previous installation
echo 8  Configure automatic index refresh
echo 9  Open local management dashboard
choice /C 123456789 /N /M "Choose 1-9: "
set "n=%errorlevel%"
if "%n%"=="9" goto manager
if "%n%"=="8" goto autoindex
if "%n%"=="7" goto rollback
if "%n%"=="6" goto updates
if "%n%"=="5" goto tests
if "%n%"=="4" goto index
if "%n%"=="3" goto diagnose
if not "%n%"=="1" if not "%n%"=="2" exit /b 1
:setup
"%P%" -m pip install --timeout 90 -r requirements.txt
if errorlevel 1 goto fail
if "%n%"=="1" (
  "%P%" manage.py write
) else if "%n%"=="upgrade" (
  "%P%" manage.py upgrade
) else (
  "%P%" manage.py readonly
)
if errorlevel 1 goto fail
goto done
:updates
"%P%" manage.py check-update
if errorlevel 1 goto fail
goto done
:rollback
"%P%" manage.py rollback
if errorlevel 1 goto fail
goto done
:tests
"%P%" -c "import mcp,httpx,regex,tomlkit,pypdf,pypdfium2,docx,openpyxl,PIL" 2>nul
if errorlevel 1 (
  echo Install Python dependencies first with option 1 or 2, or follow README.md for offline tests.
  goto fail
)
"%P%" selftest.py
if errorlevel 1 goto fail
goto done
:manager
"%P%" dashboard.py
if errorlevel 1 goto fail
exit /b 0
:autoindex
"%P%" manage.py auto-index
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
exit /b 0
