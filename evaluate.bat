@echo off
REM Run the RAG evaluation from the repository root.
REM Usage: evaluate.bat [--judge llm|embedding|none] [--limit N] ...
setlocal
cd /d "%~dp0backend"
if not exist ".venv\Scripts\python.exe" (
  echo Could not find backend\.venv\Scripts\python.exe
  echo Create the venv and install requirements first.
  exit /b 1
)
".venv\Scripts\python.exe" evaluate.py %*
exit /b %ERRORLEVEL%
