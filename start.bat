@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PATH=%LocalAppData%\Programs\Python\Python310;%LocalAppData%\Programs\Python\Python310\Scripts;%PATH%"

echo ========================================
echo  wechatdesk console - 127.0.0.1:8787
echo  Keep Weixin 4.x logged in
echo ========================================

python -c "import fastapi,uvicorn,cryptography,psutil,uiautomation,pyperclip" 2>nul
if errorlevel 1 (
  echo Installing dependencies...
  python -m pip install -r "%~dp0requirements.txt"
)

start "" "http://127.0.0.1:8787/"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8787 --app-dir "%~dp0"
pause
