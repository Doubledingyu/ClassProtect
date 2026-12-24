@echo off
title 课堂管理系统 Windows 一体机客户端 安装
cd /d "%~dp0"
echo ====================================================
echo   课堂管理系统 Windows 教学一体机客户端 安装向导
echo   版本 1.0.8
echo ====================================================
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未检测到 Python 3。
  echo 请先安装 Python 3.8 及以上版本，安装时务必勾选 "Add Python to PATH"，
  echo 安装完成后重新双击本文件。
  pause
  exit /b 1
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3,8) else 1)"
if errorlevel 1 (
  echo [错误] 需要 Python 3.8 及以上版本，请升级后重试。
  pause
  exit /b 1
)
echo [1/3] 正在检查屏幕广播/画面采集组件 Pillow ...
python -c "import PIL" >nul 2>nul
if errorlevel 1 (
  echo        未安装，正在尝试联网安装（需要能访问互联网）...
  python -m pip install --disable-pip-version-check -q pillow
  python -c "import PIL" >nul 2>nul
  if errorlevel 1 (
    echo        [警告] Pillow 安装失败。离线环境可下载 pillow 的 whl 文件后执行：
    echo               python -m pip install 文件名.whl
    echo        没有 Pillow 时：广播接收窗口/监控截图不可用，其他功能正常。
  ) else (
    echo        已安装 Pillow。
  )
) else (
  echo        已安装 Pillow。
)
echo [2/3] 正在打开配置窗口 ...
where pythonw >nul 2>nul
if errorlevel 1 (
  start "" python "%~dp0setup_gui.py"
) else (
  start "" pythonw "%~dp0setup_gui.py"
)
echo [3/3] 配置窗口已打开：请填写管理端地址、机房/功能室、管理员密码，
echo       然后点「加入控制系统」。加入成功后会在桌面创建
echo       ClassProtect-Setup（配置）和 ClassProtect-Broadcast（广播）两个快捷方式。
echo.
timeout /t 8 >nul
exit /b 0
