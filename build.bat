@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean wechatdesk.spec
echo 打包完成：dist\wechatdesk
pause
