@echo off
setlocal EnableExtensions
cd /d "%~dp0"

REM ============================================================
REM  RAG Graph QA - dependency installer (Windows)
REM
REM    install.bat        create (or reuse) .venv in the project root
REM                       and install all dependencies
REM
REM  Safe to re-run: an existing .venv is reused and pip skips
REM  packages that are already installed.
REM
REM  Requires Python 3.10+ with "Add python.exe to PATH" checked.
REM ============================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "VENV=%ROOT%\.venv"
set "VENV_PY=%VENV%\Scripts\python.exe"

REM ---- locate requirements.txt (project root first, then backend\) ----
set "REQ="
if exist "%ROOT%\requirements.txt" set "REQ=%ROOT%\requirements.txt"
if not defined REQ if exist "%ROOT%\backend\requirements.txt" set "REQ=%ROOT%\backend\requirements.txt"
if not defined REQ (
  echo [x] requirements.txt not found.
  echo     Looked in "%ROOT%" and "%ROOT%\backend".
  goto fail
)

REM ---- locate a Python 3.10+ interpreter ----
set "PY="
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
  )
)
if not defined PY (
  echo [x] Python 3.10+ was not found.
  echo     Install it from https://www.python.org/downloads/ and tick
  echo     "Add python.exe to PATH" during setup, then run install.bat again.
  echo     If Python is already installed, try the "py" launcher or open a
  echo     new terminal so the updated PATH takes effect.
  goto fail
)

REM ---- create the virtual environment (idempotent) ----
if exist "%VENV_PY%" (
  echo [*] Reusing existing virtual environment: "%VENV%"
) else (
  echo [*] Creating virtual environment: "%VENV%"
  %PY% -m venv "%VENV%"
  if errorlevel 1 (
    echo [x] Failed to create the virtual environment in "%VENV%".
    echo     If the folder is locked, close programs using it and retry.
    goto fail
  )
)

REM ---- install dependencies ----
echo [*] Upgrading pip...
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 (
  echo [x] Failed to upgrade pip. Check your network or proxy settings.
  goto fail
)

echo [*] Installing dependencies from "%REQ%" ...
"%VENV_PY%" -m pip install -r "%REQ%"
if errorlevel 1 (
  echo [x] Dependency installation failed. See the pip output above.
  goto fail
)

echo.
echo [OK] Dependencies installed.
echo      Virtual environment: "%VENV%"
echo      Activate it with:    "%VENV%\Scripts\activate.bat"
echo      Or run the app with: "%VENV%\Scripts\python.exe" backend\run.py
goto done

:fail
echo.
echo Installation failed. Fix the error above and run install.bat again.
pause

:done
endlocal
