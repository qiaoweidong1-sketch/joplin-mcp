@echo off
setlocal
call "%~dp0START.cmd" --install
exit /b %errorlevel%
