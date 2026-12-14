# 工作台与桌面工具

[回到安装说明](../README.md)

## kitty

启动器 `~/.local/bin/kitty-workbench` 在启动 kitty 前设置 `GLFW_IM_MODULE=ibus`，保留显式指定的其他输入法。GNOME 可在「设置 → 键盘 → 自定义快捷键」中把 `Ctrl+Alt+T` 绑定到这个文件的绝对路径。如果系统已经占用该组合键，请按自己的偏好调整。中文输入使用桌面上现有的 IBus 输入源，例如智能拼音。

### 常驻页

| 按键 | 页面 | 常见用法 |
| --- | --- | --- |
| 1 | SSH 快连 | 按 `A` 粘贴 `ssh -p 2222 dev@studio.example.org`，按 `N` 添加别名。按 `F` 浏览相同主机的文件。 |
| 2 | 技能管理 | 从 Agents、Codex、Claude 等目录读取 `SKILL.md`。按 `G` 登记项目路径，按 `C` 查看更多来源。 |
| 3 | 软件管理 | 查看本地命令和桌面入口，按 `C` 查看更多软件包，按 `Enter` 展开操作。 |
| 4 | 服务管理 | 查看 systemd 服务、定时器及登录启动项，区分运行状态和自启状态。系统级操作可能要求 sudo。 |
| 5 | SFTP 文件 | 支持书签、FileZilla 站点、SSH 别名和终端 SFTP。图形浏览依赖 Nautilus、GVfs 和 GTK 3。 |
| 6 | 远程桌面 | 用 Remmina 打开 RDP、VNC 和 SSH 桌面。网关与复杂隧道配置交给原生客户端。 |

图形客户端按需安装。

```bash
sudo apt install nautilus gvfs-backends filezilla remmina remmina-plugin-rdp remmina-plugin-vnc
```

在其他终端中运行 `~/.local/bin/kitty-hub ssh` 也可直接进入连接列表。可选页面名为 `ssh`、`skills`、`software`、`services`、`sftp` 和 `desktop`。

### 连接和环境

- Bash 在命令提示符处响应分屏请求，借助 Linux 的 `/proc` 和同用户 Unix 套接字读取目录与导出变量。新窗格可能继承当前 shell 的凭据环境变量。分屏前留意当前环境。
- 默认不会给服务器添加公钥。仅在有目标主机管理权限时，可设置 `KITTY_HUB_ENROLL_KEY=1` 再启动工作台。对保存的目标，工作台可能尝试独立验证公钥登录，在写入远端 `authorized_keys` 前会询问。拒绝后继续正常会话。
- SSH 桌面在已认证的远端账号下执行临时辅助脚本。X11 可共享当前桌面，Wayland 或无桌面环境可选择启动独立 Openbox 桌面。缺少依赖时会先列出包名，确认后才使用远端 apt 和 sudo。关闭连接会结束临时共享，已安装的软件包会保留。
- 工作台收藏、备注和最近连接默认保存在 `~/.local/state/kitty-hub/`，技能归档位于 `~/.local/share/kitty-hub/`。SSH、FileZilla、Remmina 的原生配置仍由各自程序使用。撤销 dotfiles 安装不会回滚使用工作台期间对这些数据的修改。

### 本机覆盖项

把 [local.conf.example](../kitty/local.conf.example) 中需要的行放进 `~/.config/kitty/local.conf`。例如切换字体、使用不透明背景、指定项目技能根目录或替换截图中显示的机器名。

```conf
font_family monospace
background_opacity 1.0
env KITTY_HUB_PROJECTS=/path/to/projects
env KITTY_HUB_TITLE=demo
```

项目根目录默认是 `~/Projects`。组件按标准 Ubuntu 主目录布局安装，其他 XDG 目录布局需要自行调整。

## Bash 与 VS Code

`bash` 模块向 `~/.bashrc` 和 `~/.profile` 追加加载语句。打开新终端后，`s` 等价于 `ssh`，提示符显示 Git 分支。若已安装 NVM、Miniconda 或 ble.sh，会从 `~/.nvm`、`~/miniconda3`、`~/.local/share/blesh` 加载。可将 ROS 或个人别名放入 `~/.config/dotfiles/local.bash`，参见 [示例](../shell/local.bash.example)。

```bash
set-proxy                         # 当前 shell 使用回环地址的 7897 端口
set-proxy http://127.0.0.1:8080   # 也可指定地址
unset-proxy                       # 清除当前 shell 的常见代理变量
```

`code-proxy` 模块新增独立桌面入口和 `~/.local/bin/code-proxy`，默认调用 `/usr/bin/code`。环境变量 `DESKTOP_PROXY_URL`、`DESKTOP_NO_PROXY` 可更改代理地址和直连列表，`CODE_BINARY` 可指定其他可执行文件。桌面入口使用桌面会话的环境变量。

[VS Code 示例](../extras/vscode/) 提供浅色主题、Python 格式化器、项目文件监听排除项和取消 `Ctrl+J` 的面板绑定。安装器不覆盖 VS Code 用户配置。请按需合并，尤其留意示例中关闭删除和拖放确认的两项设置。

## 其他可选模块

以下命令在仓库根目录运行。所有模块都只部署启动器、配置或自写脚本。

| 模块 | 运行前准备 |
| --- | --- |
| `wechat` | 微信位于 `/usr/bin/wechat`。启动器为 GTK、Qt 和 XIM 选择 IBus。 |
| `todesk` | 需要 `/usr/bin/bwrap` 和 `/opt/todesk/bin/ToDesk`。仅对 ToDesk 隐藏 `/media/$USER`，没有该目录时隐藏 `/media`。这个启动器仍允许访问其他文件系统路径。 |
| `freecad` | 将 AppImage 解包结果放在 `~/applications/freecad/squashfs-root/`，确认 `AppRun` 可执行。 |
| `crosspaste` | 程序位于 `~/.local/opt/crosspaste/bin/crosspaste`。启用服务前请核对应用的剪贴板同步偏好。 |
| `codex-check` | 依赖 `/usr/lib/chatgpt/resources/codex` 和 `notify-send`。检查会查询 npm 的公开版本标签，并在本地记录结果。不会自行升级或重启服务。 |

### Antigravity 跟随 GNOME 代理

需要 GNOME、Python GI、可运行 npm 的 Node.js，以及 `~/.local/opt/antigravity/antigravity`。使用随仓库提交的锁文件安装依赖。

```bash
./install.py --apply antigravity
npm ci --prefix "$HOME/.local/lib/antigravity-system-network" --ignore-scripts
~/.local/bin/antigravity
```

启动时为当前进程创建只监听回环地址的临时代理，认证信息按次随机生成。辅助进程使用 GNOME 的代理决策，也会在存在本机 Clash Verge 接口时观察策略变化。切换策略可能断开应用的已有连接。应用启动器依赖其 Electron 运行时支持以 Node 模式执行脚本。

### 用户服务和定时器

安装 `crosspaste` 或 `codex-check` 只放置 unit 文件。按需选用以下命令。Codex 检查默认每天北京时间 09:00 运行，也可单次调用 `~/.local/bin/codex-app-server-check`。

```bash
systemctl --user daemon-reload
systemctl --user enable --now crosspaste.service
systemctl --user enable --now codex-app-server-update-check.timer
```

撤销安装前，可先停用自己启用的服务。撤销后再执行一次 `systemctl --user daemon-reload`。手动安装的 npm 依赖和程序数据会保留。

```bash
systemctl --user disable --now crosspaste.service
systemctl --user disable --now codex-app-server-update-check.timer
```
