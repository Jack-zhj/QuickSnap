@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/2] 生成图标...
python make_icon.py
if errorlevel 1 goto :fail
echo [2/2] 打包单文件 exe（精简 Qt 模块）...
pyinstaller --noconfirm --clean QuickSnap.spec
if errorlevel 1 goto :fail
echo(
echo 打包完成: %~dp0dist\QuickSnap.exe
exit /b 0
:fail
echo 打包失败，请检查上方错误信息。
exit /b 1
