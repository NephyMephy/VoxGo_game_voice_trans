@echo off
setlocal
cd /d "%~dp0"
if exist "VoxGo.exe" (
  start "" "VoxGo.exe" --mode server %*
) else (
  python main.py --mode server %*
)
