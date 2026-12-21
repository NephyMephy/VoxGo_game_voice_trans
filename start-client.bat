@echo off
setlocal
cd /d "%~dp0"
if exist "VoxGo.exe" (
  start "" "VoxGo.exe" --mode client %*
) else if exist ".venv-win\Scripts\python.exe" (
  .\.venv-win\Scripts\python.exe main.py --mode client %*
) else (
  python main.py --mode client %*
)
