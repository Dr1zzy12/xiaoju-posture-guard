@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 Python，请先从 https://www.python.org/downloads/ 安装 Python 3.10~3.15（安装时勾选 Add Python to PATH）。
    pause
    exit /b 1
)

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [1/3] 正在创建独立虚拟环境 .venv...
    python -m venv "%~dp0.venv"
    if errorlevel 1 (
        echo [失败] 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

echo [2/3] 正在安装 OpenCV / PyQt6 与基础运行库...
"%~dp0.venv\Scripts\python.exe" -m pip install --only-binary=:all: --timeout 60 --retries 3 -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo [提示] 官方源较慢或失败，正在自动切换清华镜像源重试...
    "%~dp0.venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: --timeout 60 --retries 3 -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [失败] 基础依赖安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

echo [3/3] 正在安装 MediaPipe（离线模型已随仓库自带，无需额外下载）...
"%~dp0.venv\Scripts\python.exe" -m pip install --only-binary=:all: --no-deps --timeout 60 --retries 3 mediapipe
if errorlevel 1 (
    "%~dp0.venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: --no-deps --timeout 60 --retries 3 mediapipe
    if errorlevel 1 (
        echo [失败] MediaPipe 安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

echo.
echo [全部就绪] 现在可以直接双击 "2_启动小橘桌宠.bat" 开始使用啦！
pause
