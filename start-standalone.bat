@echo off
setlocal
cd /d "%~dp0"
if exist "VoxGo.exe" (
  start "" "VoxGo.exe" --mode standalone %*
) else (
  python main.py --mode standalone %*
)
