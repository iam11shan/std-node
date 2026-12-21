@echo off
cd /d "%~dp0"
if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" serve.py %*
) else (
  python serve.py %*
)
