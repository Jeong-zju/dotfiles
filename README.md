# Ubuntu Dotfiles · kitty 工作台

我把常用的连接、命令和桌面工具放在 kitty 的第一个标签里。打开终端就能选 SSH 主机、浏览 SFTP 文件、找技能或管理本机服务。想继续敲命令，按 `Q` 回到终端。想再开一个同环境的窗格，点顶栏的「左右分屏」或「上下分屏」。

![kitty 工作台的 SSH 快连页，顶部有分屏和快捷键按钮，右侧展示所选别名的连接详情](docs/workbench.png)

*截图来自独立测试桌面。主机、账号和备注均为示例。*

## 安装工作台

在 Ubuntu 24.04、Bash、kitty 0.51.1 和系统 Python 3.12 上测试。分屏和标签栏使用 kitty 的内部 Python 接口，其他版本可能需要调整。建议先用 `kitty --version` 确认版本。

1. 准备 kitty 和 kitten。启动器优先查找 `~/.local/kitty.app/bin`，也支持从 `PATH` 启动。字体使用 JetBrainsMono Nerd Font 和 Noto Sans CJK，缺少前者时可在本地改用 `monospace`。
2. 安装 Python 依赖和基础工具。

   ```bash
   sudo apt install git openssh-client python3-wcwidth python3-yaml python3-lxml \
       python3-gi gir1.2-gtk-3.0 libglib2.0-bin fonts-noto-cjk
   ```

3. 获取配置并查看即将写入的路径。也可以解压发布包，在解压后的目录运行安装器。

   ```bash
   git clone https://github.com/Jeong-zju/dotfiles.git
   cd dotfiles
   ./install.py
   ```

4. 核对预览后，以普通用户安装并启动。

   ```bash
   ./install.py --apply
   ~/.local/bin/kitty-workbench
   ```

默认只安装 `kitty` 模块。它会写入 `~/.config/kitty`、两个启动命令和一个桌面入口，并在 `~/.bashrc` 末尾追加分屏辅助脚本的加载语句。原生 `kitty` 也会读取这份配置。脚本复制文件，安装完成后可移动仓库。

**已有配置**　遇到同名普通文件且内容或权限不同时，安装器默认停止。先检查差异，需要替换时用 `./install.py --apply --backup`。遇到符号链接会停止，避免误改其指向的文件。启动文件按需追加，保留原有内容。

**撤销安装**　每次写入前，安装器会把原文件存入 `~/.local/state/dotfiles/backups/<编号>/`，并打印撤销命令。先运行 `./install.py --undo <编号>` 预览，再加 `--apply` 执行。建议从最近的一次开始。安装后有改动的文件会阻止撤销，便于手动合并。备份可能含有个人配置，请留在本机。

## 常用操作

| 快捷键 | 作用 |
| --- | --- |
| `Ctrl+Alt+K` / `Q` | 返回工作台 / 从工作台回到终端 |
| `Ctrl+Shift+N` | 新开带工作台的窗口 |
| `Ctrl+Shift+Enter` | 根据可用空间分屏 |
| `Ctrl+Shift+Alt+V` / `Ctrl+Shift+Alt+H` | 左右 / 上下分屏 |
| `Ctrl+Shift+F1` / `Ctrl+Shift+F2` | 快捷键查询 / 窗格管理 |
| `1` 至 `6` | SSH、技能、软件、服务、SFTP、远程桌面 |
| `/`、空格、`M` | 筛选、收藏、备注 |
| `A` / `F` | 输入地址快连 / 从 SSH 列表打开文件管理器 |

比如，在一个 Bash 终端中切到项目目录、激活虚拟环境，再点左右分屏。新窗格会继承目录和导出的变量。普通 SSH 分屏会在相同目标新开登录会话，远端进程、未导出的变量和编辑中的命令仍留在原窗格。

已有连接从本机 `~/.ssh/config` 及其 Include 文件读取。也可以在终端单独启动某页，例如 `~/.local/bin/kitty-hub sftp`。更多示例见 [工作台与桌面工具](docs/usage.md)。

## 按需选装

模块名可以组合。比如，同时安装 Bash 习惯和 VS Code 代理启动器，先运行 `./install.py bash code-proxy`，确认后运行 `./install.py --apply bash code-proxy`。

| 模块 | 内容 |
| --- | --- |
| [kitty](kitty/) | 常驻工作台、鼠标分屏、快捷键速查、IBus 启动器 |
| [bash](shell/) | Git 分支提示符、SSH 简写、代理开关、NVM 登录加载和可选 Conda、ble.sh 集成 |
| [code-proxy](bin/code-proxy) | 仅为 VS Code 子进程设置代理，另附 [编辑器设置样例](extras/vscode/) |
| [wechat](desktop/wechat.desktop) | 带 IBus 环境变量的微信启动器 |
| [todesk](bin/todesk) | 用 bubblewrap 为 ToDesk 隐藏可移动设备的自动挂载目录 |
| [antigravity](extras/antigravity/) | 让 Antigravity 后端使用 GNOME 的代理设置，支持路由变化后重新连接 |
| [freecad](extras/freecad/) | 为解包的 FreeCAD AppImage 添加启动命令和桌面入口 |
| [crosspaste](systemd/crosspaste.service) | CrossPaste 桌面入口和用户级服务 |
| [codex-check](extras/codex-check/) | Codex app server 版本检查、桌面通知和可选定时器 |

安装器不会下载应用、启用服务、修改系统快捷键或连接远端。可选模块所需的程序路径、依赖和启用方式见 [使用说明](docs/usage.md)。

## 本地数据和权限

- 个人改动可放在 [kitty 本地配置](kitty/local.conf.example) 和 [Bash 本地配置](shell/local.bash.example) 对应的用户目录里。不要把实际主机、代理凭据或个人环境文件提交到仓库。
- SSH 默认直接调用 OpenSSH。公钥登记需要单独开启并在连接时确认。远程桌面切换到 SSH 和安装远端组件也有确认提示。
- 工作台会读写本机真实配置。软件卸载、删除条目、修改服务等操作会影响当前系统，请先核对确认页。工作台标签仅获准使用 kitty 的 `launch` 命令，无需开启全局远程控制。
- 源码不包含 SSH 配置、私钥、公钥、连接历史、书签、剪贴板、应用数据、第三方可执行文件或字体。测试中的主机和认证样例使用虚构数据或运行时临时生成的文件。

## 验证

在仓库根目录运行 `./tests/run`。测试使用临时用户目录，包含工作台、安装、回退和启动器检查。需要系统 Python 3.11 以上及前述依赖。缺少 kitty、kitten 或 FileZilla 辅助工具时，对应测试可能跳过。
