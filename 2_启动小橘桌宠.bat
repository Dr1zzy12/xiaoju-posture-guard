@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo [提示] 首次使用请先双击运行 "1_首次使用_安装依赖.bat" 安装运行环境！
    pause
    exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0xiaoju_app.py"
