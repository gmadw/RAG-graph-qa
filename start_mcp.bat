@echo off
setlocal
cd /d "%~dp0"

REM ============================================================
REM  RAG Graph QA MCP Server (Windows)
REM    start_mcp.bat                          stdio transport (default)
REM    start_mcp.bat --transport streamable-http --port 8731
REM ============================================================

set "PY="
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
  set "PY="%VENV_PY%""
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
  exit /b 1
)

%PY% -c "from mcp.server.fastmcp import FastMCP" >nul 2>nul
if errorlevel 1 (
  echo [*] Installing compatible MCP SDK ^(v1.x^)...
  %PY% -m pip install "mcp>=1.30,<2.0"
  if errorlevel 1 (
    echo [x] Failed to install dependencies.
    exit /b 1
  )
)

%PY% backend\mcp_server.py %*
