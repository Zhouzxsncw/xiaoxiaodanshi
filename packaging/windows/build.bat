@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0..\.."

where python >nul 2>nul
if errorlevel 1 (
    echo 未找到 python，请先安装 Python 3.10 x64 并勾选 Add to PATH。
    pause
    exit /b 1
)

if not exist .venv-win (
    python -m venv .venv-win
    if errorlevel 1 goto :fail
)
call .venv-win\Scripts\activate.bat

python -m pip install --upgrade pip
python -m pip install -r packaging\windows\requirements-windows.txt
if errorlevel 1 goto :fail

pyinstaller --noconfirm --clean packaging\windows\xiaoxiaodanshi.spec
if errorlevel 1 goto :fail

if not exist dist\XiaoXiaoDanShi\config mkdir dist\XiaoXiaoDanShi\config
copy /Y config\automation.json dist\XiaoXiaoDanShi\config\ >nul
copy /Y config\accounts.example.json dist\XiaoXiaoDanShi\config\ >nul
copy /Y packaging\windows\README.txt dist\XiaoXiaoDanShi\Windows使用说明.txt >nul

echo.
echo 打包完成：dist\XiaoXiaoDanShi\XiaoXiaoDanShi.exe
echo 运行时需要本机已安装 Google Chrome。
pause
exit /b 0

:fail
echo.
echo 打包失败，请查看上方错误信息。
pause
exit /b 1
