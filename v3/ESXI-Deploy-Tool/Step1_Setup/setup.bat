@echo off
rem Create C:\esxi-env from the offline packages in the wheels folder. Needs Python 3.13 (64-bit).
set "PY=C:\Python313\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -c "import sys; sys.exit(sys.version_info[:2]!=(3,13) or sys.maxsize<2**32)"
if errorlevel 1 (
  echo ERROR: Python 3.13 64-bit not found. Edit PY in this file.
  pause
  exit /b 1
)
"%PY%" -m venv C:\esxi-env
if errorlevel 1 goto fail
C:\esxi-env\Scripts\python.exe -m pip install --no-index --find-links "%~dp0wheels" pyvmomi pycdlib requests cryptography
if errorlevel 1 goto fail
C:\esxi-env\Scripts\python.exe -c "import pyVmomi, pycdlib, requests, cryptography; print('OK: C:/esxi-env is ready')"
if errorlevel 1 goto fail
pause
exit /b 0
:fail
echo FAILED, see the message above.
pause
exit /b 1
