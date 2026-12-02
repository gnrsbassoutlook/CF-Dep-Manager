@echo off
chcp 65001 >nul
setlocal

set "PYTHON_DIR=E:\ComfyUI\python"
set "SCRIPT_FILE=%~dp0CF-Dep-Manager.py"

rem 换电脑/换盘符时不用手改：上面的路径不存在就往常见位置再找一遍
if not exist "%PYTHON_DIR%\python.exe" (
    for %%P in (
        "E:\ComfyUI\python"
        "F:\ComfyUI\python"
        "D:\ComfyUI\python"
        "C:\ComfyUI\python"
        "%~dp0..\python"
        "%~dp0python"
    ) do (
        if exist "%%~P\python.exe" set "PYTHON_DIR=%%~P"
    )
)

if not exist "%PYTHON_DIR%\python.exe" (
    echo [ERROR] Python not found: %PYTHON_DIR%\python.exe
    echo Please edit this bat file and set correct PYTHON_DIR
    pause
    exit /b 1
)

if not exist "%SCRIPT_FILE%" (
    echo [ERROR] Script not found: %SCRIPT_FILE%
    echo Please keep launch.bat and CF-Dep-Manager.py in the same folder
    pause
    exit /b 1
)

echo ==============================================
echo    CF-Dep-Manager 启动中
echo    URL: http://127.0.0.1:8186
echo    关闭此窗口即可停止服务
echo ==============================================
echo.

"%PYTHON_DIR%\python.exe" "%SCRIPT_FILE%"

pause
