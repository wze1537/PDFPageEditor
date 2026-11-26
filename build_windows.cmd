@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem ---- Check that all required project files are present ----
for %%F in ("app_qt.py" "PDFEditor.spec" "icon.ico" "requirements.txt") do (
  if not exist "%~dp0%%~F" (
    echo [ERROR] Missing file: %~dp0%%~F
    echo.
    echo Please copy the COMPLETE project folder to this location.
    echo Required files: app_qt.py, PDFEditor.spec, icon.ico, requirements.txt
    pause
    exit /b 1
  )
)

if exist ".venv\Scripts\python.exe" goto venv_ready

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -m venv .venv
) else (
  where python >nul 2>nul
  if errorlevel 1 goto no_python
  python -m venv .venv
)
if errorlevel 1 goto failed

:venv_ready
set "PYTHON=%~dp0.venv\Scripts\python.exe"
"%PYTHON%" -m pip install --upgrade pip
if errorlevel 1 goto failed
"%PYTHON%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto failed

echo.
echo Building PDFEditor.exe ... (onefile build, this takes a few minutes)
"%PYTHON%" -m PyInstaller --noconfirm --clean "%~dp0PDFEditor.spec"
if errorlevel 1 goto failed

echo.
echo BUILD COMPLETE
echo FILE: %~dp0dist\PDFEditor.exe
pause
exit /b 0

:no_python
echo Python 3.10 or newer is required.
pause
exit /b 1

:failed
echo BUILD FAILED
pause
exit /b 1
