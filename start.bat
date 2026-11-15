@echo off
setlocal
cd /d "%~dp0"

REM ============================================================
REM  RAG Graph QA launcher (Windows)
REM    start.bat                        main service (port 8730)
REM    start.bat --port 8010            main service on a custom port
REM    start.bat --mock                 main + mock model service
REM    start.bat --mock --port 8010     options can be combined
REM    start.bat --mock-only            mock model service only
REM    start.bat --help                 show usage
REM
REM    The browser opens the homepage automatically once the main
REM    service is ready (any mode except --mock-only).
REM ============================================================

set "MODE=main"
set "ARG_PORT="
set "ARG_MOCK_PORT="

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--help" goto usage
if /I "%~1"=="-h" goto usage
if /I "%~1"=="--mock" goto arg_mock
if /I "%~1"=="--mock-only" goto arg_mock_only
if /I "%~1"=="--port" goto arg_port
if /I "%~1"=="-p" goto arg_port
if /I "%~1"=="--mock-port" goto arg_mock_port
echo [x] Unknown option: %~1
goto usage

:arg_mock
set "MODE=mock"
shift
goto parse_args

:arg_mock_only
set "MODE=mock-only"
shift
goto parse_args

:arg_port
if "%~2"=="" (
  echo [x] --port requires a value, e.g. --port 8010
  goto fail
)
set "ARG_PORT=%~2"
shift
shift
goto parse_args

:arg_mock_port
if "%~2"=="" (
  echo [x] --mock-port requires a value, e.g. --mock-port 9998
  goto fail
)
set "ARG_MOCK_PORT=%~2"
shift
shift
goto parse_args

:args_done
REM Environment variables still work as defaults; CLI arguments take precedence.
if not defined PORT set "PORT=8730"
if not defined MOCK_PORT set "MOCK_PORT=9999"
if defined ARG_PORT set "PORT=%ARG_PORT%"
if defined ARG_MOCK_PORT set "MOCK_PORT=%ARG_MOCK_PORT%"

echo(%PORT%| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
  echo [x] Invalid port: "%PORT%" - use a number like 8010
  goto fail
)
echo(%MOCK_PORT%| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
  echo [x] Invalid mock port: "%MOCK_PORT%" - use a number like 9998
  goto fail
)

REM ---- port availability check (fail early with a readable hint) ----
call :port_busy %PORT%
if errorlevel 1 (
  echo [x] Port %PORT% is already in use.
  echo     Most likely an earlier instance of this app is still running.
  echo.
  echo     Option 1: just open http://127.0.0.1:%PORT% - it may already be serving.
  echo     Option 2: stop the old process, then run this script again:
  echo                 netstat -ano ^| findstr :%PORT%
  echo                 taskkill /PID ^<pid^> /F
  echo     Option 3: use another port:
  echo                 start.bat --port 8010
  goto fail
)

REM ---- prefer .venv created by install.bat, otherwise locate a usable Python ----
set "PY="
set "IS_VENV="
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
  set "PY="%VENV_PY%""
  set "IS_VENV=1"
  echo [*] Using virtual environment: "%~dp0.venv"
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  where py >nul 2>nul && set "PY=py"
)
if not defined PY (
  echo [x] Python not found. Install Python 3.10+ with "Add to PATH" checked.
  echo     https://www.python.org/downloads/
  goto fail
)

REM ---- dependency check ----
if defined IS_VENV (
  REM Check every requirement and name the missing package instead of
  REM silently installing (the venv is managed by install.bat).
  set "MISSING="
  call :need_dep fastapi fastapi
  call :need_dep uvicorn uvicorn
  call :need_dep httpx httpx
  call :need_dep multipart python-multipart
  call :need_dep pypdf pypdf
  call :need_dep docx python-docx
  call :need_dep fitz pymupdf
  call :need_dep PIL pillow
  call :need_dep networkx networkx
  call :need_dep numpy numpy
  if defined MISSING (
    echo.
    echo [x] The virtual environment ".venv" is incomplete.
    echo     Run install.bat to install the packages listed above, then start again.
    echo     Or delete the ".venv" folder to fall back to the system Python.
    goto fail
  )
) else (
  %PY% -c "import fastapi" >nul 2>nul
  if errorlevel 1 (
    echo [*] First run: installing dependencies, this may take a few minutes...
    %PY% -m pip install -r backend\requirements.txt
    if errorlevel 1 goto fail
  )
)

if /I "%MODE%"=="mock-only" call :check_mock_port
if /I "%MODE%"=="mock" call :check_mock_port

if /I "%MODE%"=="mock-only" (
  echo [*] Mock model service: http://127.0.0.1:%MOCK_PORT%/v1
  %PY% mock_server.py --port %MOCK_PORT%
  goto done
)

if /I "%MODE%"=="mock" (
  set "RAG_MOCK=1"
  echo [*] Mock model service: http://127.0.0.1:%MOCK_PORT%/v1
  start "RAG Mock Server" /min cmd /c "%PY% mock_server.py --port %MOCK_PORT%"
  timeout /t 2 >nul
  echo     Mock service runs in a separate minimized window; close it when done.
  echo     Main service points LLM / Embedding / Rerank to Mock automatically.
  echo.
)

REM ---- auto-open the browser once the main service answers ----
REM Background poller (up to 5 minutes); silently gives up if the service never comes up.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 300;$i++){try{$r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%PORT%/' -TimeoutSec 2;if($r.StatusCode -ge 200 -and $r.StatusCode -lt 500){Start-Process 'http://127.0.0.1:%PORT%/';exit}}catch{Start-Sleep 1}}"
echo [*] Browser will open automatically when ready: http://127.0.0.1:%PORT%
echo [*] Main service: http://127.0.0.1:%PORT%
echo     Press Ctrl+C to stop
echo.
%PY% backend\run.py --port %PORT%
goto done

:check_mock_port
call :port_busy %MOCK_PORT%
if errorlevel 1 (
  echo [x] Mock port %MOCK_PORT% is already in use.
  echo     Another mock service may still be running. Stop it or use another port:
  echo                 start.bat --mock --mock-port 9998
  goto fail
)
exit /b 0

:port_busy
REM returns 0 when the port is free, 1 when something is listening on it
netstat -ano | findstr /C:":%~1 " | findstr /C:"LISTENING" >nul 2>nul
if errorlevel 1 exit /b 0
exit /b 1

:need_dep
REM %~1 = import name, %~2 = pip package name
%PY% -c "import %~1" >nul 2>nul
if errorlevel 1 (
  echo [x] Missing dependency: %~2
  set "MISSING=1"
)
exit /b 0

:usage
echo Usage:
echo   start.bat                        start main service on port 8730
echo   start.bat --port 8010            start main service on a custom port
echo   start.bat -p 8010                same as --port
echo   start.bat --mock                 start main service + mock model service
echo   start.bat --mock --port 8010     combine options in any order
echo   start.bat --mock-only            start mock model service only
echo   start.bat --mock-port 9998       custom mock service port
echo   start.bat --help                 show this help
echo.
echo Environment variables (CLI arguments take precedence):
echo   PORT        main service port, default 8730
echo   MOCK_PORT   mock service port, default 9999
goto done

:fail
echo.
echo Startup failed. Fix the error above and try again.
pause

:done
endlocal
