@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 server.py
  goto :end
)
where python >nul 2>nul
if %errorlevel%==0 (
  python server.py
  goto :end
)
echo [錯誤] 找不到 Python 3！
echo 請先前往 https://www.python.org/downloads/ 安裝 Python 3（安裝時記得勾選 Add Python to PATH）。
start "" "https://www.python.org/downloads/"
pause
:end
