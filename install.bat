@echo off
chcp 65001 >nul
echo ============================================
echo   VoxGo - 环境安装
echo ============================================
echo.

    :: 检查 Python 3.11
    py -3.11 --version >nul 2>&1
    if %errorlevel% equ 0 (
        set "PYTHON_CMD=py -3.11"
    ) else (
        python --version >nul 2>&1
        if %errorlevel% neq 0 (
            echo [错误] 未找到 Python，请先安装 64 位 Python 3.11
            echo 下载地址: https://www.python.org/downloads/
            pause
            exit /b 1
        )
        set "PYTHON_CMD=python"
    )

    %PYTHON_CMD% --version
    %PYTHON_CMD% -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,11) else 1)" >nul 2>&1
if %errorlevel% neq 0 (
        echo [错误] 未找到可用的 Python 3.11。请运行: py -3.11 -m venv .venv-win
    pause
    exit /b 1
)

    if not exist ".venv-win\Scripts\python.exe" (
        echo [1/4] 创建 .venv-win Python 3.11 虚拟环境...
        %PYTHON_CMD% -m venv .venv-win
    )

    echo [2/4] 升级 pip...
    .\.venv-win\Scripts\python.exe -m pip install --upgrade pip

    echo [3/4] 安装依赖包（含 PyAudioWPatch，用于捕获系统声音）...
    .\.venv-win\Scripts\python.exe -m pip install -r requirements.txt

    echo [4/4] 安装提示 VB-Cable 虚拟音频设备（可选）...
echo.
echo 请手动下载安装 VB-Cable:
echo https://vb-audio.com/Cable/
echo.
echo ============================================
echo   安装完成！
echo ============================================
echo.
echo 使用前请:
echo   1. 编辑 config.json，填入你的硅基流动 API Key
echo   2. 音频设备优先选择 [系统声音] / Loopback，不要选普通麦克风
echo   3. 运行 run.bat 启动 VoxGo
echo.
pause
