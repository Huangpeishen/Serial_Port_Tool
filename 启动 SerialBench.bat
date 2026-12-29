@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 未找到 .venv，请先运行: python -m venv .venv ^&^& .venv\Scripts\pip install -e .
  pause
  exit /b 1
)
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "run_gui.py"
) else (
  ".venv\Scripts\python.exe" "run_gui.py"
)
