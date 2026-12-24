# 开源说明与引用清单（OPEN_SOURCE）

本文说明**课堂管理系统（ClassProtect）用到了哪些第三方组件、引用了哪些开放协议/接口、调用了哪些外部工具、哪些是自研代码**。随包给终端用户的精简声明为 `THIRD_PARTY_NOTICES.txt`，各许可证全文在 `licenses/`。

- 本软件许可：**GPL-3.0-only**（见根目录 `LICENSE` 与 `licenses/GPL-3.0.txt`），版权归开发者 **吴丁丁** 所有。
- 源码仓库：<https://github.com/Doubledingyu/ClassProtect>（Release 附完整源码包）
- 联系方式：吴丁丁 · 电话/微信 13080232879（微信同号）· 邮箱 491261694@qq.com

---

## 1. 自研代码（未复制任何开源项目源码）

`agent/`、`manager/`、`windows_client/`、`installer/`、`tools/`、`build.sh` 以及界面与文档均为自研代码，**未从其他开源项目复制源代码**；只在公开协议/接口规范层面参考了第 4 节列出的定义。各源码文件头部带 `SPDX-License-Identifier: GPL-3.0-only` 与版权注释。

## 2. 随包分发的第三方组件（银河麒麟端，`vendor/` 内置运行时）

位于 `build/client/opt/labprotect/vendor/` 与 `build/manager/opt/labprotect-manager/vendor/`（体积较大的二进制运行时不进源码仓库，随 Release 安装包分发）。

| 组件 | 版本 | 许可证 | 用途 | 位置 / 备注 |
| --- | --- | --- | --- | --- |
| Python 运行时 | 3.8 | PSF License Agreement | 运行服务端、管理端、学生端、悬浮栏等 | `vendor/bin/python3.8`、`vendor/lib/python3.8/`（含标准库） |
| PyQt5 | 5.15.4 | GPL-3.0（或商业许可） | 管理端 / 学生端图形界面 | `vendor/lib/python3.8/site-packages/PyQt5`；`.so` 动态链接**系统提供的 Qt5** 共享库（libQt5Core/QtGui/QtWidgets/QtNetwork/QtDBus 等，未随包复制）；Qt5 本身为 LGPL-3.0 / GPL-3.0（或商业许可） |
| sip（PyQt5 附带） | 随 PyQt5 | GPL-3.0（或商业许可） | PyQt5 绑定运行库 | 同上目录 |
| requests | 2.22.0 | Apache-2.0 | 管理端 / 学生端调用服务端 HTTP API | `site-packages/requests` |
| urllib3 | 1.25.8 | MIT | requests 的 HTTP 传输层 | `site-packages/urllib3` |
| certifi | 2019.11.28 | MPL-2.0 | HTTPS 根证书包 | `site-packages/certifi` |
| chardet | 3.0.4 | LGPL-2.1 | 文本编码检测 | `site-packages/chardet` |
| idna | 2.8 | BSD-3-Clause | 国际化域名 | `site-packages/idna` |
| six | 1.14.0 | MIT | Python 2/3 兼容层 | `site-packages/six.py` |
| pkg_resources（setuptools 附带） | 随包 | MIT | 包资源 / 版本工具 | `site-packages/pkg_resources` |
| Noto Sans CJK（Regular / Bold） | 随包 | SIL OFL 1.1 | 界面中文字体 | `vendor/fonts/NotoSansCJK-*.ttc` |
| Droid Sans Fallback | 随包 | Apache-2.0 | 备用中文字体 | `vendor/fonts/DroidSansFallbackFull.ttf` |
| Qt 中文翻译 `qt_zh_CN.qm` | 随包 | LGPL-3.0 / GPL-3.0 | Qt 标准对话框中文翻译 | `vendor/translations/qt_zh_CN.qm` |

> 说明：PyQt5 由 Riverbank Computing 以 GPL-3.0 或商业许可双授权提供；本软件整体按 GPL-3.0 发布，与之相容。

## 3. Windows 教学一体机客户端（`windows_client/`）

这些组件**不随本软件分发**，由 Windows 系统或用户环境提供（安装脚本 `1_双击安装.bat` 会检查/安装）：

| 组件 | 许可证 | 用途 / 获取方式 |
| --- | --- | --- |
| Python 3（3.8+） | PSF License Agreement | 运行客户端与配置窗口；用户机器已安装（安装脚本检查版本） |
| Tcl/Tk（tkinter） | Tcl/Tk License（BSD 风格） | 配置窗口、消息弹窗、广播窗口界面；随 Python 发行版提供 |
| Pillow（PIL） | HPND License | 屏幕采集（`ImageGrab`）、JPEG 编解码与广播窗口显示；由安装脚本 `pip install pillow` 获取（可离线 whl 安装） |
| winget | MIT（Microsoft，Windows 包管理器） | 批量安装 / 更新 / 卸载软件时调用（系统自带或应用商店安装） |
| PowerShell | Windows 自带（Microsoft） | 安装 / 系统配置脚本调用 |
| Win32 API（user32 / gdi32 / kernel32 / winreg 等） | Windows 系统 API | 经 Python `ctypes` 调用：键鼠注入（`SendInput`）、抓屏（`BitBlt`）、窗口/注册表自启等；不复制、不分发任何系统二进制 |

其余为 Python 标准库（socket、http.server、urllib、json、hmac、hashlib、ctypes、subprocess、threading、queue 等）。

## 4. 参考的开放协议、接口规范与系统库（只按公开定义调用，不复制其源码）

| 名称 | 来源 / 归属 | 许可 | 在本软件中的用途 |
| --- | --- | --- | --- |
| `org_kde_kwin_fake_input` 协议 | KDE KWayland（Copyright 2015 Martin Gräßlin，KDE e.V. 代理条款） | LGPL-2.1-or-later | Wayland 会话下输入注入；`wlinput.py` 按协议定义用 `ctypes` 独立实现客户端调用 |
| Linux 输入子系统 UAPI（evdev 事件结构、`EVIOCGRAB` 等 ioctl 常量） | Linux 内核 | GPL-2.0 WITH Linux-syscall-note | `evdevlock.py` 独占物理键鼠（禁用键鼠 / 锁屏）；仅使用常量与接口定义，不含内核代码 |
| Xlib（libX11）+ XTEST 扩展（libXtst） | X.Org / X11 | MIT/X11 风格 | `x11pointer.py`、`agent.py` 经 `ctypes` 调用：指针移动/点击/滚轮、键盘（XTEST）、窗口枚举与最大化（EWMH） |
| libwayland-client | Wayland 项目 | MIT | `wlinput.py` 连接 Wayland 合成器 |
| EWMH（Extended Window Manager Hints）规范 | freedesktop.org | 规范（非代码） | 窗口枚举、激活、最大化 |
| D-Bus 与 systemd-logind（`org.freedesktop.login1` 等）接口 | freedesktop.org / systemd | LGPL-2.1+ | 系统总线调用（会话、电源相关） |
| 其他系统基础库（glibc、libpthread、libdl、libm、libgcc 等） | 系统提供 | — | 运行时依赖，未随包复制 |
| Win32 API（见第 3 节） | Microsoft | 系统接口 | Windows 客户端调用 |

## 5. 外部可选工具（不随本软件分发；系统或用户安装，存在时调用、缺失时功能降级）

| 工具 | 许可证 | 用途 |
| --- | --- | --- |
| xdotool | BSD-3-Clause | X11 会话下键鼠注入兜底、窗口操作兜底 |
| wmctrl | GPL-2.0+ | X11 窗口激活 / 最大化兜底 |
| scrot | GPL-2.0+ | X11 下抓屏 |
| ImageMagick（`import` 等） | ImageMagick License（Apache-2.0 加附加声明） | X11 下抓屏兜底 |
| gnome-screenshot | GPL-2.0+ | 抓屏兜底（部分桌面环境） |
| xinput | MIT/X11 风格（X.Org） | X11 下禁用 / 恢复物理键鼠（无 evdev 权限时的兜底） |
| systemctl / loginctl / reboot / poweroff / dbus-send | systemd / util-linux / D-Bus 各自许可（LGPL-2.1+ / GPL-2.0+） | 关机、重启、会话操作 |

以上工具均在运行时按 `PATH` 查找；许可证与版权归各自项目所有，许可全文请从各项目官方渠道获取。

## 6. 仅构建 / 开发 / 自检使用（不随发行物分发）

- 构建：bash、dpkg-deb（GPL-2.0+）、tar、gzip、zip/unzip（Info-ZIP）、系统 python3。
- 自检脚本 `tools/verify_*.py`：系统 Python 3 + 系统 PyQt5（许可证同上表）。
- 这些工具仅用于从源码构建与验证，不在安装包内。

## 7. 许可证文件与源代码获取

- 本软件：GPL-3.0-only，全文见 `LICENSE` 与 `licenses/GPL-3.0.txt`。
- 第三方许可证全文：`licenses/`（GPL-3.0、LGPL-2.1、LGPL-3.0、Apache-2.0、MPL-2.0、BSD-3-Clause、MIT、OFL-1.1、Python-3.8-LICENSE）。
- 随包声明（管理端「设置 → 查看开源组件与许可声明」）：`THIRD_PARTY_NOTICES.txt`。
- 完整对应源代码：<https://github.com/Doubledingyu/ClassProtect>、Release 源码包，或按书面要求向开发者吴丁丁索取；第三方组件的源代码请从各项目官方发布渠道获取。

> 本文仅为开源组件归属与许可信息汇总，不构成法律意见。
