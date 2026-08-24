@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title 安卓测试台

echo ============================================
echo  安卓测试台  D:\AndroidTestConsole
echo ============================================
echo.

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "LOG=%~dp0last-run.log"
echo [%date% %time%] start > "%LOG%"

where py >nul 2>nul
if %ERRORLEVEL%==0 (
  set "PY=py -3"
) else (
  where python >nul 2>nul
  if %ERRORLEVEL%==0 (
    set "PY=python"
  ) else (
    echo [错误] 未找到 Python 3，请先安装并勾选 Add python.exe to PATH。
    echo 没找到 Python >> "%LOG%"
    pause
    exit /b 1
  )
)

if not exist "%VENV_PY%" (
  echo [1/3] 正在创建虚拟环境...
  %PY% -m venv .venv >> "%LOG%" 2>&1
  if not exist "%VENV_PY%" (
    echo [错误] 创建虚拟环境失败，详见 last-run.log
    type "%LOG%"
    pause
    exit /b 1
  )
) else (
  echo [1/3] 虚拟环境已存在。
)

set "PIP_INDEX=-i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn"

"%VENV_PY%" -c "import fastapi,uiautomator2,uvicorn,yaml" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo [2/3] 正在安装依赖，请等 1-3 分钟，不要关窗口...
  echo.
  "%VENV_PY%" -m pip install -r "%~dp0e2e\requirements.txt" %PIP_INDEX%
  if errorlevel 1 (
    echo 清华镜像失败，改用官方源...
    "%VENV_PY%" -m pip install -r "%~dp0e2e\requirements.txt"
  )
  "%VENV_PY%" -c "import fastapi,uiautomator2,uvicorn,yaml"
  if errorlevel 1 (
    echo [错误] 依赖没装上，详见 last-run.log
    pause
    exit /b 1
  )
) else (
  echo [2/3] 依赖已就绪。
)

echo.
echo [3/3] 启动服务，3 秒后打开浏览器...
echo 地址: http://127.0.0.1:8765
echo 关掉本窗口即停止。
echo.
rem server.py opens the browser itself. Avoid spawning another cmd.exe that can
rem outlive this console and make shutdown diagnostics ambiguous.
"%VENV_PY%" "%~dp0e2e\server.py"
set ERR=%ERRORLEVEL%
echo 服务已退出 code=%ERR% >> "%LOG%"
if not "%ERR%"=="0" (
  echo [错误] 服务启动失败 code=%ERR%，详见 last-run.log
)
pause
