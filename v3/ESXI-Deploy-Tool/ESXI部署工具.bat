@echo off
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 echo NOTE: not running as administrator. Right-click this file and choose Run as administrator.
if not exist C:\esxi-env\Scripts\python.exe call "%~dp0Step1_Setup\setup.bat"
if not exist C:\esxi-env\Scripts\python.exe exit /b 1
C:\esxi-env\Scripts\python.exe "%~dp0run.py"
pause
