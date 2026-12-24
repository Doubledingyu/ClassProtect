# 课堂管理系统（ClassProtect）

当前正式版本：**1.0.8**（版本号自 3.1.128 起重置为 1.0.0 正式版本线，延续此前 3.1.x 全部功能；1.0.1 修复学生端悬浮栏更新后点击无反应；1.0.2 修复学生机远程控制后鼠标左键卡住点不动/键盘不能用，并重做 Windows 教学一体机客户端、去掉冻结/还原功能；1.0.3 修复教师端「关闭软件」误关学生机桌面会话组件（ukuismserver / 任务栏 cpis-panel-service / panel-daemon / panel-remote）导致点关机、注销、重启无反应；1.0.4 修复监控视图点“广播本机屏幕”时同功能室未勾选的学生也收到广播，改为只向勾选的学生机广播（按 token 定向放行）；1.0.5 优化监控视图画面墙勾选操作：单击卡片只选这一台（再点取消）、Ctrl+单击加选/减选、Shift+单击连选、点空白取消全部勾选（不再全选）、空白拖动框选（Ctrl 追加）、小方框与全选/全不选/反选按钮保留；1.0.6 修复主窗口收起到顶部悬浮条后点悬浮条命令（文件分发/文件收集/键鼠同步等）又把主界面弹出来的问题，收起后只执行命令/弹独立小窗口，不再弹主窗口；1.0.7 修复键鼠同步窗口的“同步目标”不跟随全选/改选（仍按打开窗口时的旧勾选），改为实时跟随当前勾选、点开始前再刷新；1.0.8 软件更名为「课堂管理系统（ClassProtect）」，全部界面标题/提示/安装包/文档/仓库同步改名，桌面保存目录改为「课堂管理系统」并自动迁移旧「机房还原」目录，内部服务名与路径保持 labprotect 以兼容升级；安装包文件名为 `课堂管理端_1.0.8_双击安装.deb`、`课堂客户端_1.0.8_双击安装.deb`、`课堂管理系统_1.0.8_一键安装包.run`，Windows 端为 `dist/Windows一体机客户端/` 文件夹）。

银河麒麟 V10 课堂管理系统：教师机管理端（Python + PyQt5）、学生机客户端（Python + PyQt5 + systemd 服务）、Windows 教学一体机辅助端，以及一键安装包与构建脚本。

## 下载与发布

- 安装包与源码压缩包见 GitHub Releases：<https://github.com/Doubledingyu/ClassProtect/releases>
- 本仓库为源码仓库：不含 `dist/` 下的构建产物，也不含 `build/**/vendor/` 内置的 Python/PyQt5 运行库（体积较大的二进制运行时不在仓库内）。安装包请直接下载 Releases 中的资产：
  - `labprotect-manager_<版本>_arm64.deb`（教师机管理端）
  - `labprotect-client_<版本>_arm64.deb`（学生机客户端，银河麒麟 V10 arm64）
  - `labprotect-all-in-one_<版本>_arm64.run`（管理端 + 客户端一体安装包）
  - `labprotect-windows-client_<版本>.zip`（Windows 一体机辅助端）
  - `labprotect-source_<版本>.tar.gz`（完整源码包，含文档与打包树脚本）
  - `labprotect-repo_<版本>.zip`（源码仓库整包，与 main 分支同内容）
  - `SHA256SUMS.txt`（全部附件的 SHA-256 校验值）
- 版本变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## 已验证机型与使用范围

仅对下表中的机型做过完整的功能测试（安装、学生机上线、屏幕监控/广播、远程控制、键鼠同步、文件分发、关机/重启/注销、还原保护等）。**表外机型请先按自己的实际使用场景逐项自测，确认可用后再投入课堂；未验证机型不保证效果。** 精力有限，维护与排障优先覆盖下表机型，请理解。

| 机型 / 系统 | CPU 架构 | 组件 | 测试结论 | 测试日期 |
| --- | --- | --- | --- | --- |
| 银河麒麟桌面操作系统 V10 SP1（UKUI 桌面） | aarch64（arm64） | 管理端 + 学生端 | 主要功能通过；键鼠同步见下方“已知问题” | 2026-12-24 |
| Windows 10 / 11 教学一体机 | x64 | Windows 辅助端（不含冻结/还原） | 待验证，请自测后反馈 | — |

如果你在某个机型上完整测试过（含上述各项），欢迎把**机型、系统版本、CPU 架构、逐项结论（通过/失败）**发给作者或开 Issue，补充到上表，注明测试人。

## 已知问题

- **键鼠同步（教师端 → 学生机）仍存在问题**：目前不能保证在所有机型/桌面环境下生效，可能出现学生机收不到键鼠事件、同步不生效或行为异常。该功能暂按“实验性”使用——**课堂使用前请先在目标机型上实测**；需要稳定接管学生机时，优先用“远程控制”或“屏幕广播”。
- 远程控制/其它功能的问题以 GitHub Issues 记录为准：<https://github.com/Doubledingyu/ClassProtect/issues>

## 用到了哪些开源组件、引用了哪些

- **随包分发的第三方组件（银河麒麟端 `vendor/`）**：Python 3.8（PSF License Agreement）、PyQt5 5.15.4 / sip（GPL-3.0 或商业许可，Riverbank Computing；动态链接系统 Qt5，未随包复制）、requests 2.22.0（Apache-2.0）、urllib3 1.25.8（MIT）、certifi 2019.11.28（MPL-2.0）、chardet 3.0.4（LGPL-2.1）、idna 2.8（BSD-3-Clause）、six 1.14.0（MIT）、pkg_resources（MIT）、Noto Sans CJK（SIL OFL 1.1）、Droid Sans Fallback（Apache-2.0）、Qt 中文翻译 `qt_zh_CN.qm`（LGPL-3.0 / GPL-3.0）。
- **Windows 一体机客户端（不随本软件包分发，由用户环境提供）**：Python 3.8+（PSF License Agreement）、tkinter / Tcl/Tk（Tcl/Tk License，随 Python）、Pillow（HPND License，安装脚本 `pip install pillow` 获取）、winget（MIT，Windows 包管理器）、PowerShell（Windows 自带）、Win32 API（经 `ctypes` 调用：`SendInput`、`BitBlt` 等）。
- **参考的开放协议 / 系统接口（只按公开定义调用，未复制其源码）**：KDE KWayland `org_kde_kwin_fake_input`（LGPL-2.1-or-later，Copyright 2015 Martin Gräßlin）、Linux 输入子系统 UAPI（GPL-2.0 WITH Linux-syscall-note，evdev 事件结构 / `EVIOCGRAB`）、libX11 + libXtst（XTEST，MIT/X11 风格）、libwayland-client（MIT）、EWMH（freedesktop.org）、D-Bus / systemd-logind 接口。
- **外部可选工具（不随本软件包分发，系统存在时调用、缺失时功能降级）**：xdotool（BSD-3-Clause）、wmctrl（GPL-2.0+）、scrot（GPL-2.0+）、ImageMagick（ImageMagick License）、gnome-screenshot（GPL-2.0+）、xinput、systemctl / loginctl / dbus-send 等系统命令。
- **仅构建 / 自检使用（不随发行物分发）**：bash、dpkg-deb、tar、zip/unzip、系统 python3 与系统 PyQt5（`tools/verify_*.py`）。

逐项版本、用途、位置与许可说明见仓库根目录 **[OPEN_SOURCE.md](OPEN_SOURCE.md)**；随包给终端用户的声明为 `THIRD_PARTY_NOTICES.txt`，许可证全文见 `licenses/`。

## 开源许可

- 本软件整体以 **GNU General Public License version 3（GPL-3.0-only）** 开源发布，版权归开发者 **吴丁丁** 所有；许可证全文见 [LICENSE](LICENSE)。
- 您可以按 GPL-3.0 自由使用、复制、修改、合并、发布和分发本软件（包括商业性分发和收费服务）。**对外分发时必须**：附带 GPL-3.0 全文与协议、保留原有版权与许可声明、标明修改内容与日期、以 GPL-3.0 向接收者提供完整对应源代码，且不得附加额外限制。仅在内部使用或修改而不对外分发时无需公开修改。
- 《软件使用许可及免责协议（GPL-3.0 开源版）》全文见 `manager/manager.py` 中的 `DISCLAIMER_TEXT`，也可在管理端“设置 → 查看《软件使用许可及免责协议》”查看。
- 随包第三方开源组件（Python 3.8、PyQt5 5.15.4、requests、urllib3、certifi、chardet、idna、six、pkg_resources、Noto Sans CJK / Droid Sans Fallback 字体、Qt 中文翻译等）分别适用各自许可证：清单/版权/合规说明见 `THIRD_PARTY_NOTICES.txt`（源码仓库中位于 `manager/THIRD_PARTY_NOTICES.txt`，构建时同步到安装包根目录与源码包顶层），许可证全文见 `licenses/`（源码仓库中位于 `manager/licenses/`）。

## 作者与联系方式

- 开发者：吴丁丁
- 电话 / 微信：13080232879（微信同号）
- 邮箱：491261694@qq.com

问题反馈、缺陷报告、修改建议及对应源代码获取均可通过以上方式联系；推荐在 GitHub 提交 Issue：<https://github.com/Doubledingyu/ClassProtect/issues>。

**报障请尽量附上这些信息**（缺了很难远程定位）：机型 / 系统版本（如银河麒麟 V10 SP1）/ CPU 架构、软件版本（见安装目录下 `VERSION`）、具体现象与复现步骤、截图，以及 `/var/log/labprotect-agent.log`（学生机）或管理端日志片段。欢迎提交补丁（PR）与更多机型的测试结果。

## 目录结构

- `agent/`：学生端核心源码（`agent.py`、`protect.py`、`dirtywatch.py`、`x11pointer.py` 等）
- `manager/`：管理端核心源码（`manager.py`、`server.py`、`inputcapd.py`、`reset_password.py`、`common/` 等）、`THIRD_PARTY_NOTICES.txt` 与 `licenses/`
- `windows_client/`：Windows 教学一体机客户端源码（`agent_win.py`、`wininput.py`、`winbroadcast.py`、`winui.py`、`setup_gui.py` 等，重做版，不含冻结/还原功能；`tools/make_windows_client.py` 输出到 `dist/Windows一体机客户端/`）
- `installer/`：一键安装包（`.run`）安装脚本
- `tools/`：自检与验证脚本（`verify_*.py` 等）
- `build/client/`、`build/manager/`：两端 deb 打包树（`vendor/` 为随包内置的 Python/PyQt5 运行时）
- `build.sh`：构建、打包与自检入口（`./build.sh all` 生成两端 deb 与一键安装包）

## 代码来源说明

业务代码（`agent/`、`manager/`、`shell` 脚本、界面与文档）为自研代码，未从其他开源项目复制源代码。开发中参考的公开协议/接口：`org_kde_kwin_fake_input` Wayland 协议（KDE KWayland，LGPL-2.1-or-later，Copyright 2015 Martin Gräßlin，`wlinput.py` 仅按协议定义独立实现，不包含其源码）、Linux 输入子系统 UAPI 常量与结构定义（GPL-2.0 WITH Linux-syscall-note）。`xdotool`、`wmctrl`、`scrot`、ImageMagick、ffmpeg 等为系统外部工具，不随本软件分发。

## 构建与自检

```bash
./build.sh all      # 同步源码 → 语法检查 → 打包两端 deb 与一键安装包 → 自检
./build.sh verify   # 只跑自检（可用 LABPROTECT_SKIP_FULLCHECK=1 LABPROTECT_SKIP_E2E=1 跳过耗时项）
```

构建依赖：bash、dpkg-deb、python3；界面自检需系统 PyQt5（无显示环境可用 `QT_QPA_PLATFORM=offscreen`）。

> 说明：完整打包所需的随包运行时（`build/client/opt/labprotect/vendor`、`build/manager/opt/labprotect-manager/vendor`，含 Python 3.8 / PyQt5 5.15.4 等）不在本源码仓库内；仅运行源码自检只需 `python3` 与系统 PyQt5（`/usr/bin/python3 tools/verify_*.py`）。
