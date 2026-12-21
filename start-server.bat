@echo off
setlocal
cd /d "%~dp0"
if exist "VoxGo.exe" (
  start "" "VoxGo.exe" --mode server %*
) else if exist ".venv-win\Scripts\python.exe" (
  .\.venv-win\Scripts\python.exe main.py --mode server %*
) else (
  python main.py --mode server %*
)
