# 小小丹师 · Windows 挂机启动器

Windows 10/11 x64 桌面版：首次添加账号后自动启动挂机与本地状态面板，关闭窗口隐藏到系统托盘，挂机继续运行。
仓库不包含任何真实账号、Cookie 或登录状态；账号只保存在本机。

---

## 0. 准备环境

必须安装：

1. **Windows 10/11 x64**
2. **Python 3.10 x64**（安装时勾选 `Add python.exe to PATH`）
3. **Google Chrome**（机器人使用本机 Chrome 登录，不会自带 Chromium）
4. 可访问 GitHub、PyPI 和游戏服务器

检查：

```bat
python --version
```

应显示 `Python 3.10.x`。

---

## 1. 克隆仓库（windows 分支）

SSH（已配置 GitHub 密钥）：

```bat
git clone -b windows git@github.com:Zhouzxsncw/xiaoxiaodanshi.git
cd xiaoxiaodanshi
```

或 HTTPS：

```bat
git clone -b windows https://github.com/Zhouzxsncw/xiaoxiaodanshi.git
cd xiaoxiaodanshi
```

> 私有仓库使用 HTTPS 时需要 GitHub Token 作为密码。

---

## 2. 启动方式 A：直接运行源码（推荐先这样验证）

在仓库根目录执行：

```bat
py -3.10 -m venv .venv-win
.venv-win\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python launcher.py
```

如果 `py` 不存在，把第一条改成：

```bat
python -m venv .venv-win
```

如果 PowerShell 不允许激活脚本，可以不激活，直接：

```bat
.venv-win\Scripts\python.exe launcher.py
```

启动后会自动弹出启动器窗口；没有账号时会自动弹出“添加账号”。

---

## 3. 首次进入游戏

1. 在“添加账号”窗口填写：
   - 游戏账号
   - 密码
   - 显示名称（可选，留空则同游戏账号）
2. 点“保存”后会自动：
   - 启动挂机进程；
   - 启动本地面板 `http://127.0.0.1:8765` 并打开浏览器；
   - 用保存的账号密码自动登录游戏。
3. 如果出现验证码：
   - 自动 OCR 最多尝试 2 次；
   - 失败后面板会弹出验证码输入框，输入 4 位数字即可；
   - 也可以用“登录所选账号”按钮打开可视 Chrome 手动处理。
4. 登录成功后，机器人按到期时间自动执行：
   签到、采药、炼丹、灵田、灵兽、道侣静修维护。

> “登录所选账号”需要先点“停止”，避免与自动挂机同时占用同一个 Chrome 配置。

---

## 4. 启动方式 B：打包成 exe（分发给别人/长期使用）

在 **Windows** 上执行：

```bat
packaging\windows\build.bat
```

脚本会：

- 创建 `.venv-win`；
- 安装依赖与 PyInstaller；
- 生成：

```text
dist\XiaoXiaoDanShi\XiaoXiaoDanShi.exe
dist\XiaoXiaoDanShi\_internal\
dist\XiaoXiaoDanShi\config\automation.json
dist\XiaoXiaoDanShi\config\accounts.example.json
dist\XiaoXiaoDanShi\README.md
```

之后双击 `XiaoXiaoDanShi.exe` 即可，无需再装 Python。

注意：

- **必须在 Windows 上打包**，Linux 无法交叉编译 Windows exe；
- `XiaoXiaoDanShi.exe` 和 `_internal` 文件夹必须放在一起，不能只拷 exe；
- 首次运行同样会自动弹出“添加账号”。

---

## 5. 托盘与退出

- **关闭窗口**：隐藏到系统托盘，挂机继续运行；
- **双击托盘图标**：恢复启动器窗口；
- **右键托盘图标**：
  - 显示窗口
  - 打开面板
  - **退出（停止挂机）** ← 只有这里才是真正退出并停止挂机和面板

Windows 可能把新图标折叠到任务栏右下角的 `^` 里。

---

## 6. 数据目录与账号安全

源码运行：

```text
<仓库目录>\config\accounts.json
<仓库目录>\state\
<仓库目录>\logs\
```

exe 运行：

```text
<exe 所在目录>\config\accounts.json
<exe 所在目录>\state\
<exe 所在目录>\logs\
```

若 exe 所在目录不可写（例如放在 `Program Files`），会自动改用：

```text
%LOCALAPPDATA%\XiaoXiaoDanShi
```

账号信息、Cookie、state、日志都只在本地，**不要提交到 Git，也不要发给别人**。
仓库里的 `config/accounts.example.json` 只是模板，不含真实账号。

---

## 7. 常见问题

**提示缺少 Google Chrome**
先安装 Chrome，再重新启动程序。

**面板打不开 / 端口被占用**
程序只允许运行一个实例。若 8765 被其他程序占用，可查看：

```bat
netstat -ano | findstr :8765
```

**托盘图标找不到**
点任务栏右下角 `^`，把“小小丹师”图标拖到常驻区域。

**登录一直失败**
先在启动器里点“停止”，选中账号点“登录所选账号”，用可视 Chrome 完成验证码；
面板 `http://127.0.0.1:8765` 也可以输入验证码。

**打包失败**
在 cmd 里运行 `packaging\windows\build.bat` 查看完整报错；
日志在 `logs\gui.log`、`logs\bot.log`、`logs\web.log`。

---

## 8. 目录结构

```text
launcher.py                 GUI 入口（exe 入口）
bot.py                      CLI 入口
bot/gui.py                  启动器、添加账号、托盘
bot/runner.py               六任务调度（签到/采药/炼丹/灵田/灵兽/道侣）
bot/actions.py              页面操作与解析
bot/companion.py            道侣静修维护
bot/browser.py              Chrome 持久 profile、登录、验证码
bot/web.py                  本地面板
config/automation.json      策略配置
config/accounts.example.json 账号模板（真实 accounts.json 不入库）
packaging/windows/          PyInstaller 打包配置
```

---

## 9. 分支说明

- `windows`：Windows 桌面版（本 README）
- `ubuntu`：Linux 服务器版（systemd 与 shell 启动脚本）

两个分支都不包含真实账号信息。
