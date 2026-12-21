@echo off
setlocal
cd /d "%~dp0"
if exist "VoxGo.exe" (
  start "" "VoxGo.exe" --mode standalone %*
) else if exist ".venv-win\Scripts\python.exe" (
  .\.venv-win\Scripts\python.exe main.py --mode standalone %*
) else (
  python main.py --mode standalone %*
)
