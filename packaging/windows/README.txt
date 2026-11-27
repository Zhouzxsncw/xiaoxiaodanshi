小小丹师 Windows 打包说明
=========================

环境要求
--------
- Windows 10/11 x64
- Python 3.10 x64（安装时勾选 Add python.exe to PATH）
- Google Chrome（机器人使用本机 Chrome 登录，不会打包 Chromium）
- 能访问 pypi 下载依赖

打包
----
在 Windows 上进入仓库根目录，双击或执行：

  packaging\windows\build.bat

脚本会：
1. 创建 .venv-win 并安装 requirements-windows.txt（含 PyInstaller）；
2. 用 xiaoxiaodanshi.spec 打包 onedir 版本；
3. 输出 dist\XiaoXiaoDanShi\XiaoXiaoDanShi.exe；
4. 把 config\automation.json、config\accounts.example.json 和本说明复制到输出目录。

注意：当前仓库的 CI/开发环境是 Ubuntu，无法交叉编译出 Windows exe；exe 必须在 Windows 上执行上述脚本生成。

首次运行
--------
1. 启动 XiaoXiaoDanShi.exe，首次会自动弹出“添加账号”；
2. 输入游戏账号、密码（保存在程序目录 config\accounts.json，不会上传）；
3. 添加后自动启动挂机和本地面板 http://127.0.0.1:8765；
4. 如需人工登录或处理验证码，选中账号点“登录所选账号”，或在面板输入验证码；
5. 关闭窗口会隐藏到系统托盘，挂机继续运行；双击托盘图标恢复窗口，右键托盘菜单“退出（停止挂机）”才会真正退出。

数据目录
--------
- 默认保存在 exe 所在目录（便携模式）；
- 若目录不可写（例如放在 Program Files），自动回退到 %LOCALAPPDATA%\XiaoXiaoDanShi；
- accounts.json、state\、logs\ 均为本机敏感数据，不要提交到 Git 或分享。

账号信息
--------
仓库不包含任何真实账号。config\accounts.example.json 只是模板；真实 accounts.json 已被 .gitignore 排除。
