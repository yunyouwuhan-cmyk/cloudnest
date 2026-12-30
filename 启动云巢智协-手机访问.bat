@echo off
chcp 65001 >nul
title 云巢智协 CloudNest · 手机访问（局域网）
cd /d "%~dp0"
setlocal

rem 找 Python：优先 PATH 里的 python，其次常见安装位置
set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY if exist "C:\Python312\python.exe" set "PY=C:\Python312\python.exe"
if not defined PY if exist "C:\Python311\python.exe" set "PY=C:\Python311\python.exe"
if not defined PY (
  echo.
  echo [错误] 没找到 Python。
  echo 请先安装 Python 3（安装时勾选 "Add python.exe to PATH"），再双击本文件。
  echo.
  pause
  exit /b 1
)

rem 首次运行自动补装依赖（唯一依赖 playwright）
"%PY%" -c "import playwright" >nul 2>nul
if not errorlevel 1 goto deps_ok
echo [首次运行] 本机缺少依赖 playwright，正在安装，请稍候...
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo [错误] 依赖安装失败，请手动执行下面这条命令后重试：
  echo     "%PY%" -m pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)
:deps_ok

echo ============================================================
echo    云巢智协 CloudNest · 云AI江湖 · 多AI武林大会
echo.
echo    本模式监听局域网 0.0.0.0，手机和电脑连同一个 WiFi 就能访问！
echo    启动后请看下面的"手机访问"地址和二维码；访问口令会随机生成。
echo    首次运行 Windows 可能会弹防火墙提示：勾选"专用网络"点允许。
echo    这个黑窗口请最小化，不要关闭！
echo    关闭本窗口（或按 Ctrl+C）即停止工作台（手机也就连不上了）。
echo ============================================================
echo.

"%PY%" workbench.py --host 0.0.0.0 %*
set "CODE=%ERRORLEVEL%"

echo.
if not "%CODE%"=="0" echo [提示] 工作台已退出（退出码 %CODE%），请查看上面的报错信息。
echo 按任意键关闭本窗口...
pause >nul
endlocal
