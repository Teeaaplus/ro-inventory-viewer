@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

py -3 --version >nul 2>nul
if not errorlevel 1 goto :run_py

python --version >nul 2>nul
if not errorlevel 1 goto :run_python

echo [錯誤] 找不到 Python 3！
echo 請先前往 https://www.python.org/downloads/ 安裝 Python 3（安裝時記得勾選 Add Python to PATH）。
start "" "https://www.python.org/downloads/"
pause
goto :eof

:run_py
py -3 src\server.py %*
if errorlevel 1 pause
goto :eof

:run_python
python src\server.py %*
if errorlevel 1 pause
goto :eof
